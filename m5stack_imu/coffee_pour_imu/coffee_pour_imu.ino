#include <M5StickCPlus.h>
#include <WiFi.h>
#include <HTTPClient.h>

// 請填入自己的 Wi-Fi 與 ThingSpeak Write API Key，勿將真實憑證公開。
const char* WIFI_SSID = "YOUR_WIFI_SSID";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
const char* THINGSPEAK_WRITE_API_KEY = "YOUR_THINGSPEAK_WRITE_API_KEY";

// 顯示在開機畫面，方便確認手上這台燒錄的是哪一支程式。
const char* SKETCH_NAME = "IMU basic";
const char* SKETCH_VERSION = "v1.2";

// ThingSpeak 免費頻道至少相隔 15 秒更新；設定 20 秒較穩定。
const unsigned long UPLOAD_INTERVAL_MS = 20000;
const unsigned long BUTTON_DEBOUNCE_MS = 300;
// Wi-Fi 連線逾時；超過就放棄，避免程式卡在等待迴圈裡。
const unsigned long WIFI_TIMEOUT_MS = 10000;
// IMU 剛上電時讀值不穩，先暖機並丟棄這段時間的樣本。
const unsigned long IMU_WARMUP_MS = 300;
// 開機畫面與自我檢查畫面的停留時間。
const unsigned long SPLASH_MS = 1200;
const unsigned long SELFCHECK_MS = 1800;

// 旋轉 3 之後螢幕為 240x135；文字大小 2 每字 12x16 像素，大小 1 為 6x8。
const int SCREEN_WIDTH = 240;
const int BAND_HEIGHT = 22;
const int ROW_START_Y = 30;
const int ROW_STEP_Y = 18;
const int BOOT_STEP_Y = 92;
const int BOOT_PROGRESS_Y = 106;
const int BOTTOM_BAR_Y = 122;

// 顏色集中管理，方便調整；若編譯器找不到這些名稱，改成 TFT_ 前綴版本即可。
const uint16_t COLOR_IDLE = DARKGREY;
const uint16_t COLOR_READY = WHITE;
const uint16_t COLOR_BREW = GREEN;
const uint16_t COLOR_ALERT = RED;
const uint16_t COLOR_HINT = YELLOW;

// sessionRunning 表示目前是否正在記錄一個手沖回合。
bool sessionRunning = false;
// imuReady 為 false 時不允許開始回合，避免上傳無意義的數值。
bool imuReady = false;
unsigned long sessionStartedAt = 0;
unsigned long lastUploadAt = 0UL - UPLOAD_INTERVAL_MS;
unsigned long lastButtonPressAt = 0;
// 上傳狀態必須跨迴圈保留，否則 "sent" 只會顯示一幀就被蓋掉。
const char* uploadStatus = "press A";
// 記錄上次的狀態帶樣式，只有真的改變時才重畫底色，避免每幀閃爍。
int lastBandState = -1;

int batteryPercent() {
  // AXP192 只提供電池電壓，以 3.0V~4.2V 線性換算成概略百分比。
  int percent = (int)((M5.Axp.GetBatVoltage() - 3.0) / 1.2 * 100.0);
  if (percent < 0) {
    percent = 0;
  }
  if (percent > 100) {
    percent = 100;
  }
  return percent;
}

void showBootStep(const char* message, uint16_t color) {
  // 開機的每個步驟都印在同一行，學生可以看出是卡在哪個環節。
  M5.Lcd.setTextSize(1);
  M5.Lcd.fillRect(0, BOOT_STEP_Y, SCREEN_WIDTH, 10, BLACK);
  M5.Lcd.setTextColor(color, BLACK);
  M5.Lcd.setCursor(4, BOOT_STEP_Y);
  M5.Lcd.print(message);
}

bool connectWiFi(bool showProgress) {
  if (strcmp(WIFI_SSID, "YOUR_WIFI_SSID") == 0) return false;
  // 使用 Station 模式連到既有的無線基地台。
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  // 設定逾時：SSID 或密碼打錯時仍會回到主迴圈，按鈕與畫面才不會失去反應。
  unsigned long startedAt = millis();
  while (WiFi.status() != WL_CONNECTED) {
    unsigned long waited = millis() - startedAt;
    if (waited > WIFI_TIMEOUT_MS) {
      return false;
    }
    if (showProgress) {
      // 進度條長度代表已等待的比例，學生可以預期何時會逾時。
      int filled = (int)(waited * (SCREEN_WIDTH - 8) / WIFI_TIMEOUT_MS);
      M5.Lcd.fillRect(4, BOOT_PROGRESS_Y, filled, 6, COLOR_BREW);
    }
    delay(500);
  }
  return true;
}

bool startImu() {
  // Init() 回傳 0 代表成功；失敗時所有姿態資料都不可信，必須讓學生知道。
  if (M5.IMU.Init() != 0) {
    return false;
  }

  // 上電初期讀值不穩，先持續讀取並丟棄一段時間的樣本。
  float accelX;
  float accelY;
  float accelZ;
  unsigned long startedAt = millis();
  while (millis() - startedAt < IMU_WARMUP_MS) {
    M5.IMU.getAccelData(&accelX, &accelY, &accelZ);
    delay(10);
  }
  return true;
}

bool uploadToThingSpeak(float accelX, float accelY, float accelZ, float pitch, float roll, float elapsedSeconds) {
  // Wi-Fi 斷線時先嘗試重新連線；連不上就放棄這一筆，不讓整個回合卡住。
  // 傳入 false 代表不要在量測畫面上畫進度條。
  if (WiFi.status() != WL_CONNECTED) {
    // Reconnect asynchronously; never wait 10 seconds inside an active brew.
    if (strcmp(WIFI_SSID, "YOUR_WIFI_SSID") != 0) WiFi.reconnect();
    return false;
  }
  if (strcmp(THINGSPEAK_WRITE_API_KEY, "YOUR_THINGSPEAK_WRITE_API_KEY") == 0) return false;

  HTTPClient http;
  // 將各量測值對應到 README 指定的 ThingSpeak Field 1 至 Field 6。
  String url = "http://api.thingspeak.com/update?api_key=" + String(THINGSPEAK_WRITE_API_KEY);
  url += "&field1=" + String(accelX, 3);
  url += "&field2=" + String(accelY, 3);
  url += "&field3=" + String(accelZ, 3);
  url += "&field4=" + String(pitch, 1);
  url += "&field5=" + String(roll, 1);
  url += "&field6=" + String(elapsedSeconds, 1);

  http.setConnectTimeout(1000);
  http.setTimeout(1000);
  http.begin(url);
  int httpCode = http.GET();
  String response = http.getString();
  http.end();

  // ThingSpeak 成功寫入時會回傳大於 0 的資料列編號。
  return httpCode == HTTP_CODE_OK && response.toInt() > 0;
}

void drawSplash() {
  // 開機畫面：確認燒錄的程式與版本，兩支範例才不會混淆。
  M5.Lcd.fillScreen(BLACK);
  M5.Lcd.setTextSize(2);
  M5.Lcd.setTextColor(COLOR_BREW, BLACK);
  M5.Lcd.setCursor(4, 10);
  M5.Lcd.print("Coffee Pour");
  M5.Lcd.setTextColor(COLOR_READY, BLACK);
  M5.Lcd.setCursor(4, 38);
  M5.Lcd.printf("%s %s", SKETCH_NAME, SKETCH_VERSION);
  M5.Lcd.setTextSize(1);
  M5.Lcd.setTextColor(COLOR_IDLE, BLACK);
  M5.Lcd.setCursor(4, 66);
  M5.Lcd.print("M5StickC PLUS + MPU6886");
}

void drawSelfCheck(bool wifiReady) {
  // 自我檢查畫面：出發前一次確認 IMU、網路、上傳間隔與電量。
  M5.Lcd.fillScreen(BLACK);
  M5.Lcd.setTextSize(2);
  M5.Lcd.setTextColor(COLOR_READY, BLACK);
  M5.Lcd.setCursor(4, 6);
  M5.Lcd.print("Self check");

  M5.Lcd.setTextSize(1);
  M5.Lcd.setTextColor(imuReady ? COLOR_BREW : COLOR_ALERT, BLACK);
  M5.Lcd.setCursor(4, 34);
  M5.Lcd.printf("IMU    : %s", imuReady ? "MPU6886 ready" : "NOT FOUND");

  M5.Lcd.setTextColor(wifiReady ? COLOR_BREW : COLOR_ALERT, BLACK);
  M5.Lcd.setCursor(4, 48);
  M5.Lcd.printf("WiFi   : %s", wifiReady ? WiFi.localIP().toString().c_str() : "offline");

  M5.Lcd.setTextColor(COLOR_READY, BLACK);
  M5.Lcd.setCursor(4, 62);
  M5.Lcd.printf("Upload : every %lu s", UPLOAD_INTERVAL_MS / 1000);
  M5.Lcd.setCursor(4, 76);
  M5.Lcd.printf("Battery: %d %%", batteryPercent());

  M5.Lcd.setTextColor(imuReady ? COLOR_HINT : COLOR_ALERT, BLACK);
  M5.Lcd.setCursor(4, 100);
  M5.Lcd.print(imuReady ? "Press BtnA to start a brew" : "IMU error: session disabled");
}

void drawStatusBand(float elapsedSeconds) {
  // 狀態帶用底色區分 READY / BREW，遠距離也能看出是否正在記錄。
  int bandState = sessionRunning ? 1 : 0;
  uint16_t bandColor = sessionRunning ? COLOR_BREW : COLOR_IDLE;
  if (bandState != lastBandState) {
    // 只在切換模式時重畫底色，其餘時間直接覆寫文字，畫面才不會閃爍。
    M5.Lcd.fillRect(0, 0, SCREEN_WIDTH, BAND_HEIGHT, bandColor);
    lastBandState = bandState;
  }
  M5.Lcd.setTextSize(2);
  M5.Lcd.setTextColor(BLACK, bandColor);
  M5.Lcd.setCursor(4, 3);
  // %-5s 固定欄寬，BREW 換成 READY 時才不會留下多餘的字。
  M5.Lcd.printf("%-5s %6.1fs", sessionRunning ? "BREW" : "READY", elapsedSeconds);
}

void drawValues(float accelX, float accelY, float accelZ, float pitch, float roll) {
  // 所有數值都用固定欄寬格式，加上背景色覆寫，就不需要每幀清空螢幕。
  M5.Lcd.setTextSize(2);
  M5.Lcd.setTextColor(COLOR_READY, BLACK);
  M5.Lcd.setCursor(4, ROW_START_Y);
  M5.Lcd.printf("X:%7.3f g", accelX);
  M5.Lcd.setCursor(4, ROW_START_Y + ROW_STEP_Y);
  M5.Lcd.printf("Y:%7.3f g", accelY);
  M5.Lcd.setCursor(4, ROW_START_Y + ROW_STEP_Y * 2);
  M5.Lcd.printf("Z:%7.3f g", accelZ);

  // Pitch 與 Roll 用不同顏色，和三軸原始值做區隔。
  M5.Lcd.setTextColor(COLOR_HINT, BLACK);
  M5.Lcd.setCursor(4, ROW_START_Y + ROW_STEP_Y * 3);
  M5.Lcd.printf("P:%7.1f deg", pitch);
  M5.Lcd.setCursor(4, ROW_START_Y + ROW_STEP_Y * 4);
  M5.Lcd.printf("R:%7.1f deg", roll);
}

void drawBottomBar(const char* statusText) {
  // 底部列彙整雲端、網路與電量；上傳有問題時整列轉紅色。
  bool failed = strcmp(statusText, "failed") == 0 ||
                strcmp(statusText, "no wifi") == 0 ||
                strcmp(statusText, "imu err") == 0;
  M5.Lcd.setTextSize(1);
  M5.Lcd.setTextColor(failed ? COLOR_ALERT : COLOR_IDLE, BLACK);
  M5.Lcd.setCursor(4, BOTTOM_BAR_Y);
  M5.Lcd.printf("Cloud:%-8s WiFi:%-3s BAT:%3d%%",
                statusText,
                WiFi.status() == WL_CONNECTED ? "OK" : "--",
                batteryPercent());
}

void drawScreen(float accelX, float accelY, float accelZ, float pitch, float roll, float elapsedSeconds, const char* statusText) {
  // 不再每幀清空整個畫面：以固定欄寬覆寫同一位置，消除閃爍也降低 SPI 負擔。
  drawStatusBand(elapsedSeconds);
  drawValues(accelX, accelY, accelZ, pitch, roll);
  drawBottomBar(statusText);
}

void setup() {
  // ---- 啟動順序 [1] 硬體與畫面基本設定 ----
  // LCD 方向要最先設定，之後所有畫面的座標才會正確。
  M5.begin();
  M5.Lcd.setRotation(3);
  M5.Lcd.fillScreen(BLACK);

  // ---- [2] 開機畫面 ----
  drawSplash();
  delay(SPLASH_MS);

  // ---- [3] IMU 初始化與暖機 ----
  showBootStep("IMU init...", COLOR_READY);
  imuReady = startImu();
  showBootStep(imuReady ? "IMU ok" : "IMU FAILED - check wiring/library",
               imuReady ? COLOR_BREW : COLOR_ALERT);
  delay(500);

  // ---- [4] Wi-Fi 連線；連不上也要繼續，讓學生仍能觀察 IMU 數值 ----
  showBootStep("WiFi connecting...", COLOR_READY);
  bool wifiReady = connectWiFi(true);
  if (!wifiReady) {
    uploadStatus = "no wifi";
  }
  showBootStep(wifiReady ? "WiFi ok" : "WiFi FAILED - offline mode",
               wifiReady ? COLOR_BREW : COLOR_ALERT);
  delay(500);

  // ---- [5] 自我檢查摘要 ----
  drawSelfCheck(wifiReady);
  delay(SELFCHECK_MS);

  // ---- [6] 清空畫面並強制重畫狀態帶，進入主迴圈 ----
  M5.Lcd.fillScreen(BLACK);
  lastBandState = -1;
}

void loop() {
  // 更新按鈕狀態，wasPressed() 才能偵測到 BtnA 的單次按壓。
  M5.update();

  // BtnA 在開始與停止記錄間切換；防彈跳避免一次按壓被判讀多次。
  if (M5.BtnA.wasPressed() && millis() - lastButtonPressAt > BUTTON_DEBOUNCE_MS) {
    lastButtonPressAt = millis();
    if (!imuReady) {
      // IMU 沒有初始化成功就不開始回合，避免記錄到無意義的數值。
      uploadStatus = "imu err";
    } else {
      sessionRunning = !sessionRunning;
      if (sessionRunning) {
        sessionStartedAt = millis();
        // Keep the global upload interval across sessions (ThingSpeak rate limit).
        uploadStatus = "waiting";
      } else {
        uploadStatus = "press A";
      }
    }
  }

  if (!imuReady) { drawBottomBar("imu err"); delay(100); return; }

  // accelX、accelY、accelZ 的單位為 g，靜止時可觀察到重力主要落在其中一軸。
  float accelX;
  float accelY;
  float accelZ;
  M5.IMU.getAccelData(&accelX, &accelY, &accelZ);

  // 以重力在三軸上的投影估計傾角；快速移動時的結果只代表趨勢。
  float pitch = atan2(-accelX, sqrt(accelY * accelY + accelZ * accelZ)) * 180.0 / PI;
  float roll = atan2(accelY, accelZ) * 180.0 / PI;
  float elapsedSeconds = sessionRunning ? (millis() - sessionStartedAt) / 1000.0 : 0.0;

  // 僅在記錄期間，且到達上傳間隔時，才傳送一筆雲端資料。
  if (sessionRunning && millis() - lastUploadAt >= UPLOAD_INTERVAL_MS) {
    bool uploaded = uploadToThingSpeak(accelX, accelY, accelZ, pitch, roll, elapsedSeconds);
    lastUploadAt = millis();
    uploadStatus = uploaded ? "sent" : "failed";
  }

  drawScreen(accelX, accelY, accelZ, pitch, roll, elapsedSeconds, uploadStatus);
  // 每 0.1 秒更新一次畫面與感測值。
  delay(100);
}
