#include <M5StickCPlus.h>
#include <WiFi.h>
#include <HTTPClient.h>

// 填入自己的連線資訊；實際憑證不可公開。
const char* WIFI_SSID = "YOUR_WIFI_SSID";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
const char* THINGSPEAK_WRITE_API_KEY = "YOUR_THINGSPEAK_WRITE_API_KEY";

// 顯示在開機畫面，方便確認手上這台燒錄的是哪一支程式。
const char* SKETCH_NAME = "IMU advanced";
const char* SKETCH_VERSION = "v1.2";

// ThingSpeak 免費頻道至少間隔 15 秒更新，因此上傳間隔設定為 20 秒。
const unsigned long UPLOAD_INTERVAL_MS = 20000;
const unsigned long BUTTON_DEBOUNCE_MS = 300;
// 傾角維持多久才視為注水，避免短暫晃動被誤判。
const unsigned long POUR_CONFIRM_MS = 1000;
const float POUR_ANGLE_DEGREES = 15.0;
// 互補濾波係數越接近 1，越偏重陀螺儀的快速反應。
const float FILTER_ALPHA = 0.98;
// 移動平均保留的最近加速度樣本數。
const int AVERAGE_SAMPLES = 10;
// Wi-Fi 連線逾時；超過就放棄，避免程式卡在等待迴圈裡。
const unsigned long WIFI_TIMEOUT_MS = 10000;
// 單次積分的時間上限；上傳造成的長時間停頓不可整段算進陀螺儀積分。
const float MAX_DELTA_SECONDS = 0.2;
// IMU 剛上電時讀值不穩，先暖機並丟棄這段時間的樣本。
const unsigned long IMU_WARMUP_MS = 300;
// 開機畫面與自我檢查畫面的停留時間。
const unsigned long SPLASH_MS = 1200;
const unsigned long SELFCHECK_MS = 1800;

// 旋轉 3 之後螢幕為 240x135；文字大小 2 每字 12x16 像素，大小 1 為 6x8。
const int SCREEN_WIDTH = 240;
const int BAND_HEIGHT = 22;
const int ANGLE_ROW_Y = 28;
const int TILT_BAR_Y = 52;
const int TILT_BAR_HEIGHT = 10;
const int POUR_ROW_Y = 70;
const int TOTAL_ROW_Y = 92;
const int BOOT_STEP_Y = 92;
const int BOOT_PROGRESS_Y = 106;
const int BOTTOM_BAR_Y = 122;

// 顏色集中管理，方便調整；若編譯器找不到這些名稱，改成 TFT_ 前綴版本即可。
const uint16_t COLOR_IDLE = DARKGREY;
const uint16_t COLOR_READY = WHITE;
const uint16_t COLOR_BREW = GREEN;
const uint16_t COLOR_POUR = ORANGE;
const uint16_t COLOR_ALERT = RED;
const uint16_t COLOR_HINT = YELLOW;

// 回合、注水狀態與時間統計資料。
bool sessionRunning = false;
bool pourDetected = false;
// imuReady 為 false 時不允許開始回合，避免上傳無意義的數值。
bool imuReady = false;
unsigned long sessionStartedAt = 0;
unsigned long lastUploadAt = 0UL - UPLOAD_INTERVAL_MS;
unsigned long lastButtonPressAt = 0;
unsigned long lastSensorAt = 0;
unsigned long angleExceededAt = 0;
unsigned long pourStartedAt = 0;
unsigned long totalPourMs = 0;
int pourSegments = 0;
// 上傳狀態必須跨迴圈保留，否則 "sent" 只會顯示一幀就被蓋掉。
const char* uploadStatus = "press A";
// 記錄上次的狀態帶樣式，只有真的改變時才重畫底色，避免每幀閃爍。
int lastBandState = -1;

// 三個陣列組成循環緩衝區，用來計算加速度移動平均。
float accelXSamples[AVERAGE_SAMPLES] = {0};
float accelYSamples[AVERAGE_SAMPLES] = {0};
float accelZSamples[AVERAGE_SAMPLES] = {0};
int sampleIndex = 0;
int sampleCount = 0;
float filteredPitch = 0;
float filteredRoll = 0;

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
  // 以 Station 模式連線到既有的無線網路。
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

void addAccelSample(float accelX, float accelY, float accelZ, float& averageX, float& averageY, float& averageZ) {
  // 覆寫最舊的一筆樣本，並使索引回到陣列開頭形成循環。
  accelXSamples[sampleIndex] = accelX;
  accelYSamples[sampleIndex] = accelY;
  accelZSamples[sampleIndex] = accelZ;
  sampleIndex = (sampleIndex + 1) % AVERAGE_SAMPLES;
  if (sampleCount < AVERAGE_SAMPLES) {
    sampleCount++;
  }

  // 對目前所有有效樣本取平均，降低手部震動造成的雜訊。
  averageX = 0;
  averageY = 0;
  averageZ = 0;
  for (int index = 0; index < sampleCount; index++) {
    averageX += accelXSamples[index];
    averageY += accelYSamples[index];
    averageZ += accelZSamples[index];
  }
  averageX /= sampleCount;
  averageY /= sampleCount;
  averageZ /= sampleCount;
}

void primeSensors() {
  // 先把移動平均緩衝區填滿，並用加速規角度設定濾波初值，
  // 開機第一幀就會顯示正確角度，而不是從 0 度慢慢爬上來。
  float rawX;
  float rawY;
  float rawZ;
  float averageX = 0;
  float averageY = 0;
  float averageZ = 0;
  for (int index = 0; index < AVERAGE_SAMPLES; index++) {
    M5.IMU.getAccelData(&rawX, &rawY, &rawZ);
    addAccelSample(rawX, rawY, rawZ, averageX, averageY, averageZ);
    delay(20);
  }
  filteredPitch = atan2(-averageX, sqrt(averageY * averageY + averageZ * averageZ)) * 180.0 / PI;
  filteredRoll = atan2(averageY, averageZ) * 180.0 / PI;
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

  primeSensors();
  return true;
}

void updatePourState(float pitch, float roll, unsigned long now) {
  // 任一傾角超過門檻時，才有可能進入注水狀態。
  bool exceedsAngle = fabs(pitch) >= POUR_ANGLE_DEGREES || fabs(roll) >= POUR_ANGLE_DEGREES;

  if (exceedsAngle && !pourDetected) {
    if (angleExceededAt == 0) {
      // 第一次超過門檻，只記錄起點，尚未立即判定為注水。
      angleExceededAt = now;
    } else if (now - angleExceededAt >= POUR_CONFIRM_MS) {
      // 超過門檻達指定時間後，開始一個新的注水段。
      pourDetected = true;
      // 從角度越過門檻的那一刻起算，才不會每段都少計 POUR_CONFIRM_MS。
      pourStartedAt = angleExceededAt;
      pourSegments++;
    }
  } else if (!exceedsAngle) {
    angleExceededAt = 0;
    if (pourDetected) {
      // 回到門檻內代表注水段結束，累加此段持續時間。
      totalPourMs += now - pourStartedAt;
      pourDetected = false;
    }
  }
}

bool uploadToThingSpeak(float accelX, float accelY, float accelZ, float pitch, float roll, float elapsedSeconds) {
  // 網路中斷時先重新連線；連不上就放棄這一筆，不讓整個回合卡住。
  // 傳入 false 代表不要在量測畫面上畫進度條。
  if (WiFi.status() != WL_CONNECTED) {
    // Reconnect asynchronously; never wait 10 seconds inside an active brew.
    if (strcmp(WIFI_SSID, "YOUR_WIFI_SSID") != 0) WiFi.reconnect();
    return false;
  }
  if (strcmp(THINGSPEAK_WRITE_API_KEY, "YOUR_THINGSPEAK_WRITE_API_KEY") == 0) return false;

  HTTPClient http;
  // Field 1-6 是三軸、姿態與回合時間；Field 7-8 是進階注水辨識結果。
  String url = "http://api.thingspeak.com/update?api_key=" + String(THINGSPEAK_WRITE_API_KEY);
  url += "&field1=" + String(accelX, 3);
  url += "&field2=" + String(accelY, 3);
  url += "&field3=" + String(accelZ, 3);
  url += "&field4=" + String(pitch, 1);
  url += "&field5=" + String(roll, 1);
  url += "&field6=" + String(elapsedSeconds, 1);
  url += "&field7=" + String(pourDetected ? 1 : 0);
  url += "&field8=" + String(pourSegments);

  http.setConnectTimeout(1000);
  http.setTimeout(1000);
  http.begin(url);
  int httpCode = http.GET();
  String response = http.getString();
  http.end();
  // ThingSpeak 成功建立資料列時，回應內容為大於 0 的資料列編號。
  return httpCode == HTTP_CODE_OK && response.toInt() > 0;
}

void drawSplash() {
  // 開機畫面：確認燒錄的程式與版本，兩支範例才不會混淆。
  M5.Lcd.fillScreen(BLACK);
  M5.Lcd.setTextSize(2);
  M5.Lcd.setTextColor(COLOR_POUR, BLACK);
  M5.Lcd.setCursor(4, 10);
  M5.Lcd.print("Coffee Pour");
  M5.Lcd.setTextColor(COLOR_READY, BLACK);
  M5.Lcd.setCursor(4, 38);
  M5.Lcd.printf("%s %s", SKETCH_NAME, SKETCH_VERSION);
  M5.Lcd.setTextSize(1);
  M5.Lcd.setTextColor(COLOR_IDLE, BLACK);
  M5.Lcd.setCursor(4, 66);
  M5.Lcd.printf("pour >= %.0f deg for %lu ms",
                POUR_ANGLE_DEGREES, POUR_CONFIRM_MS);
}

void drawSelfCheck(bool wifiReady) {
  // 自我檢查畫面：出發前一次確認 IMU、網路、判定門檻與電量。
  M5.Lcd.fillScreen(BLACK);
  M5.Lcd.setTextSize(2);
  M5.Lcd.setTextColor(COLOR_READY, BLACK);
  M5.Lcd.setCursor(4, 6);
  M5.Lcd.print("Self check");

  M5.Lcd.setTextSize(1);
  M5.Lcd.setTextColor(imuReady ? COLOR_BREW : COLOR_ALERT, BLACK);
  M5.Lcd.setCursor(4, 34);
  M5.Lcd.printf("IMU    : %s", imuReady ? "MPU6886 + gyro ready" : "NOT FOUND");

  M5.Lcd.setTextColor(wifiReady ? COLOR_BREW : COLOR_ALERT, BLACK);
  M5.Lcd.setCursor(4, 48);
  M5.Lcd.printf("WiFi   : %s", wifiReady ? WiFi.localIP().toString().c_str() : "offline");

  M5.Lcd.setTextColor(COLOR_READY, BLACK);
  M5.Lcd.setCursor(4, 62);
  // 開機就把目前的濾波與判定參數秀出來，學生調整後可立即確認生效。
  M5.Lcd.printf("Filter : alpha %.2f, avg %d", FILTER_ALPHA, AVERAGE_SAMPLES);
  M5.Lcd.setCursor(4, 76);
  M5.Lcd.printf("Start  : P/R %.0f deg   BAT %d %%", POUR_ANGLE_DEGREES, batteryPercent());

  M5.Lcd.setTextColor(imuReady ? COLOR_HINT : COLOR_ALERT, BLACK);
  M5.Lcd.setCursor(4, 100);
  M5.Lcd.print(imuReady ? "Press BtnA to start a brew" : "IMU error: session disabled");
}

void drawStatusBand(float elapsedSeconds) {
  // 狀態帶用底色區分三種狀態：待機灰、記錄綠、注水中橘。
  int bandState = sessionRunning ? (pourDetected ? 2 : 1) : 0;
  uint16_t bandColor = COLOR_IDLE;
  if (bandState == 1) {
    bandColor = COLOR_BREW;
  } else if (bandState == 2) {
    bandColor = COLOR_POUR;
  }
  if (bandState != lastBandState) {
    // 只在狀態切換時重畫底色，其餘時間直接覆寫文字，畫面才不會閃爍。
    M5.Lcd.fillRect(0, 0, SCREEN_WIDTH, BAND_HEIGHT, bandColor);
    lastBandState = bandState;
  }
  M5.Lcd.setTextSize(2);
  M5.Lcd.setTextColor(BLACK, bandColor);
  M5.Lcd.setCursor(4, 3);
  // %-5s 固定欄寬，BREW 換成 READY 時才不會留下多餘的字。
  M5.Lcd.printf("%-5s %6.1fs", sessionRunning ? "BREW" : "READY", elapsedSeconds);
}

void drawTiltBar(float pitch, float roll) {
  // 取目前較大的絕對傾角，畫成長條並在中央標出門檻位置，
  // 學生可以直接看到「為什麼這個動作會被判定成注水」。
  float angle = fabs(pitch) > fabs(roll) ? fabs(pitch) : fabs(roll);
  float ratio = angle / (POUR_ANGLE_DEGREES * 2.0);
  if (ratio > 1.0) {
    ratio = 1.0;
  }
  int barWidth = SCREEN_WIDTH - 8;
  int filled = (int)(barWidth * ratio);
  M5.Lcd.fillRect(4, TILT_BAR_Y, filled, TILT_BAR_HEIGHT, pourDetected ? COLOR_POUR : COLOR_READY);
  M5.Lcd.fillRect(4 + filled, TILT_BAR_Y, barWidth - filled, TILT_BAR_HEIGHT, BLACK);
  // 比例分母是門檻的兩倍，因此門檻刻度固定落在長條的正中央。
  M5.Lcd.fillRect(4 + barWidth / 2, TILT_BAR_Y - 3, 2, TILT_BAR_HEIGHT + 6, COLOR_ALERT);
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

void drawScreen(float pitch, float roll, float elapsedSeconds, const char* statusText) {
  // 不再每幀清空整個畫面：以固定欄寬覆寫同一位置，消除閃爍也降低 SPI 負擔。
  drawStatusBand(elapsedSeconds);

  M5.Lcd.setTextSize(2);
  M5.Lcd.setTextColor(COLOR_HINT, BLACK);
  M5.Lcd.setCursor(4, ANGLE_ROW_Y);
  M5.Lcd.printf("P:%6.1f R:%6.1f", pitch, roll);

  drawTiltBar(pitch, roll);

  // 進行中的注水段也要即時計入畫面上的總注水時間。
  unsigned long currentPourMs = pourDetected ? millis() - pourStartedAt : 0;
  M5.Lcd.setTextSize(2);
  M5.Lcd.setTextColor(pourDetected ? COLOR_POUR : COLOR_IDLE, BLACK);
  M5.Lcd.setCursor(4, POUR_ROW_Y);
  M5.Lcd.printf("Pour:%-3s %5.1fs", pourDetected ? "YES" : "NO", currentPourMs / 1000.0);

  M5.Lcd.setTextColor(COLOR_READY, BLACK);
  M5.Lcd.setCursor(4, TOTAL_ROW_Y);
  M5.Lcd.printf("Seg:%2d Tot:%6.1fs", pourSegments, (totalPourMs + currentPourMs) / 1000.0);

  drawBottomBar(statusText);
}

void resetSession(unsigned long now) {
  // 新回合開始時清除前一回合的時間、段數與狀態。
  sessionStartedAt = now;
  // Do not reset the global ThingSpeak upload clock between sessions.
  angleExceededAt = 0;
  pourStartedAt = 0;
  totalPourMs = 0;
  pourSegments = 0;
  pourDetected = false;
}

void setup() {
  // ---- 啟動順序 [1] 硬體與畫面基本設定 ----
  // LCD 方向要最先設定，之後所有畫面的座標才會正確。
  M5.begin();
  M5.Lcd.setRotation(3);
  M5.Lcd.fillScreen(BLACK);

  // ---- [2] 開機畫面：同時顯示目前的注水判定門檻 ----
  drawSplash();
  delay(SPLASH_MS);

  // ---- [3] IMU 初始化、暖機並預填移動平均與濾波初值 ----
  showBootStep("IMU init...", COLOR_READY);
  imuReady = startImu();
  showBootStep(imuReady ? "IMU ok" : "IMU FAILED - check wiring/library",
               imuReady ? COLOR_BREW : COLOR_ALERT);
  delay(500);

  // ---- [4] Wi-Fi 連線；連不上也要繼續，讓學生仍能觀察姿態與注水判定 ----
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
  // 主迴圈的第一輪要重新起算感測間隔，不能把開機耗時算進積分。
  lastSensorAt = 0;
}

void loop() {
  // 更新按鍵事件並取得本輪時間，所有計時共用 now。
  M5.update();
  unsigned long now = millis();

  if (M5.BtnA.wasPressed() && now - lastButtonPressAt > BUTTON_DEBOUNCE_MS) {
    // BtnA 在開始/結束手沖回合之間切換，避免按鍵彈跳重複觸發。
    lastButtonPressAt = now;
    if (!imuReady) {
      // IMU 沒有初始化成功就不開始回合，避免記錄到無意義的數值。
      uploadStatus = "imu err";
    } else {
      sessionRunning = !sessionRunning;
      if (sessionRunning) {
        resetSession(now);
        uploadStatus = "waiting";
      } else {
        if (pourDetected) {
          // 在注水中停止回合時，也要結算尚未結束的注水段。
          totalPourMs += now - pourStartedAt;
          pourDetected = false;
        }
        uploadStatus = "press A";
      }
    }
  }

  if (!imuReady) { drawBottomBar("imu err"); delay(50); return; }

  // 讀取原始三軸加速度 (g) 與角速度 (度/秒)。
  float rawAccelX;
  float rawAccelY;
  float rawAccelZ;
  float gyroX;
  float gyroY;
  float gyroZ;
  M5.IMU.getAccelData(&rawAccelX, &rawAccelY, &rawAccelZ);
  M5.IMU.getGyroData(&gyroX, &gyroY, &gyroZ);

  // 先對加速度平滑，再由重力投影算出加速規姿態角。
  float accelX;
  float accelY;
  float accelZ;
  addAccelSample(rawAccelX, rawAccelY, rawAccelZ, accelX, accelY, accelZ);
  float accelPitch = atan2(-accelX, sqrt(accelY * accelY + accelZ * accelZ)) * 180.0 / PI;
  float accelRoll = atan2(accelY, accelZ) * 180.0 / PI;

  // deltaSeconds 是本次與上次感測值間隔，用於積分陀螺儀角速度。
  float deltaSeconds = lastSensorAt == 0 ? 0 : (now - lastSensorAt) / 1000.0;
  lastSensorAt = now;
  // 上傳或其他阻塞若讓間隔過長，整段積分會讓角度暴衝，因此設上限。
  if (deltaSeconds > MAX_DELTA_SECONDS) {
    deltaSeconds = MAX_DELTA_SECONDS;
  }
  if (deltaSeconds == 0) {
    filteredPitch = accelPitch;
    filteredRoll = accelRoll;
  } else {
    // 陀螺儀讓快速轉動更即時，加速規則校正長時間漂移。
    filteredPitch = FILTER_ALPHA * (filteredPitch + gyroY * deltaSeconds) + (1.0 - FILTER_ALPHA) * accelPitch;
    // Correct along the shortest angular arc across +180/-180 degrees.
    float predictedRoll = filteredRoll + gyroX * deltaSeconds;
    float rollError = remainderf(accelRoll - predictedRoll, 360.0f);
    filteredRoll = remainderf(predictedRoll + (1.0f - FILTER_ALPHA) * rollError, 360.0f);
  }

  float elapsedSeconds = sessionRunning ? (now - sessionStartedAt) / 1000.0 : 0;
  if (sessionRunning) {
    // 僅在回合進行時更新注水狀態和上傳雲端資料。
    updatePourState(filteredPitch, filteredRoll, now);
    if (now - lastUploadAt >= UPLOAD_INTERVAL_MS) {
      bool uploaded = uploadToThingSpeak(accelX, accelY, accelZ, filteredPitch, filteredRoll, elapsedSeconds);
      lastUploadAt = millis();
      // 上傳會阻塞數秒，重設時間基準讓下一輪不把這段空窗算進積分。
      lastSensorAt = 0;  // Reseed from gravity after a blocking HTTP request.
      uploadStatus = uploaded ? "sent" : "failed";
    }
  }

  drawScreen(filteredPitch, filteredRoll, elapsedSeconds, uploadStatus);
  // 以 20 Hz 更新畫面與感測狀態。
  delay(50);
}
