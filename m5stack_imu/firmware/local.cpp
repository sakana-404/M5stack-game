#include <M5StickCPlus.h>
#include <esp_system.h>
#include <WiFi.h>

// NDJSON protocol v1. USB remains available as a fallback; WiFi uses TCP.
// MPU6886 temperature is die temperature, NOT water temperature.
constexpr char WIFI_SSID[] = "YOUR_WIFI_SSID";
constexpr char WIFI_PASSWORD[] = "YOUR_WIFI_PASSWORD";
constexpr uint16_t TCP_PORT = 8765;
constexpr uint32_t WIFI_TIMEOUT = 15000;
constexpr uint32_t WIFI_RETRY_MS = 10000;
constexpr uint32_t SAMPLE_MS = 50;
WiFiServer tcpServer(TCP_PORT);
WiFiClient tcpClient;
uint32_t lastSample = 0, lastDisplay = 0, sequence = 0, lastHost = 0, lastWifiRetry = 0;
bool imuReady = false, recording = false;
char bootId[9], deviceId[18], command[32];
size_t commandLength = 0;
float ax = 0, ay = 0, az = 0, temperature = 0;

bool readRegisters(uint8_t reg, uint8_t *data, uint8_t count) {
  Wire1.beginTransmission(0x68);
  Wire1.write(reg);
  if (Wire1.endTransmission(false) != 0) return false;
  if (Wire1.requestFrom(uint8_t(0x68), count) != count) {
    while (Wire1.available()) Wire1.read();
    return false;
  }
  for (uint8_t i = 0; i < count; ++i) data[i] = Wire1.read();
  return true;
}

bool readSample(float &gx, float &gy, float &gz) {
  // Use the same separate register reads as the vendor driver, checking each
  // transfer length. This also avoids publishing partial I2C responses.
  uint8_t accel[6], gyro[6], temp[2];
  if (!readRegisters(0x3B, accel, 6) || !readRegisters(0x43, gyro, 6) ||
      !readRegisters(0x41, temp, 2)) return false;
  auto readInt16 = [](const uint8_t *data, int i) { return int16_t((uint16_t(data[i]) << 8) | data[i + 1]); };
  // M5StickCPlus 0.1.1 Init: accelerometer ±8g; gyroscope ±2000 deg/s.
  ax = readInt16(accel, 0) / 4096.0f; ay = readInt16(accel, 2) / 4096.0f; az = readInt16(accel, 4) / 4096.0f;
  temperature = readInt16(temp, 0) / 326.8f + 25.0f;
  gx = readInt16(gyro, 0) / 16.384f; gy = readInt16(gyro, 2) / 16.384f; gz = readInt16(gyro, 4) / 16.384f;
  return true;
}

void consumeHostByte(char c, uint32_t now) {
  if (c == '\n') {
    command[commandLength] = 0;
    if (!strcmp(command, "REC 1") || !strcmp(command, "REC 0")) {
      recording = command[4] == '1';
      lastHost = now;
    }
    commandLength = 0;
  } else if (c != '\r') {
    if (commandLength < sizeof(command) - 1) command[commandLength++] = c;
    else commandLength = 0;
  }
}

void setup() {
  M5.begin();
  Serial.begin(115200);
  M5.Lcd.setRotation(3);
  M5.Lcd.fillScreen(BLACK);
  M5.Lcd.setTextSize(2);
  snprintf(bootId, sizeof(bootId), "%08lx", (unsigned long)esp_random());
  snprintf(deviceId, sizeof(deviceId), "%012llx", ESP.getEfuseMac());
  imuReady = M5.IMU.Init() == 0;
  delay(300);
  M5.Lcd.setCursor(4, 119);
  M5.Lcd.setTextSize(1);
  if (strcmp(WIFI_SSID, "YOUR_WIFI_SSID") != 0) {
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    M5.Lcd.fillRect(0, 108, 240, 18, BLACK);
    M5.Lcd.setCursor(4, 119);
    M5.Lcd.print("WiFi connecting...");
    uint32_t started = millis();
    while (WiFi.status() != WL_CONNECTED && millis() - started < WIFI_TIMEOUT) delay(250);
  }
  if (WiFi.status() == WL_CONNECTED) {
    tcpServer.begin();
    lastWifiRetry = millis();
    M5.Lcd.printf("WiFi %s:%u", WiFi.localIP().toString().c_str(), TCP_PORT);
  } else {
    lastWifiRetry = millis();
    M5.Lcd.print("WiFi retrying...");
  }
}

void loop() {
  M5.update();
  uint32_t now = millis();
  if (strcmp(WIFI_SSID, "YOUR_WIFI_SSID") != 0 && WiFi.status() != WL_CONNECTED && now - lastWifiRetry >= WIFI_RETRY_MS) {
    lastWifiRetry = now;
    WiFi.disconnect();
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    M5.Lcd.setTextSize(1);
    M5.Lcd.fillRect(0, 108, 240, 18, BLACK);
    M5.Lcd.setCursor(4, 119);
    M5.Lcd.print("WiFi retrying...");
    M5.Lcd.setTextSize(2);
  }
  if (WiFi.status() == WL_CONNECTED && !tcpServer) {
    tcpServer.begin();
  }
  if (!tcpClient || !tcpClient.connected()) {
    tcpClient = tcpServer.available();
    if (tcpClient) {
      tcpClient.setNoDelay(true);
      lastHost = now;
      tcpClient.printf("{\"type\":\"hello\",\"v\":1,\"firmware\":\"brew-lab-wifi-1.0\",\"imu_ok\":%s}\n", imuReady ? "true" : "false");
    }
  }
  // USB and TCP share the same bounded, nonblocking recording heartbeat.
  while (Serial.available()) consumeHostByte(Serial.read(), now);
  while (tcpClient && tcpClient.connected() && tcpClient.available()) {
    consumeHostByte(tcpClient.read(), now);
  }
  if (now - lastHost > 3000) recording = false;
  if (M5.BtnA.wasPressed() && recording) {
    if (Serial) Serial.println("{\"type\":\"stop\",\"v\":1}");
    if (tcpClient && tcpClient.connected()) tcpClient.println("{\"type\":\"stop\",\"v\":1}");
  }
  if (now - lastSample >= SAMPLE_MS) {
    lastSample = now;
    float gx, gy, gz;
    if (imuReady && readSample(gx, gy, gz)) {
      char sample[256];
      snprintf(sample, sizeof(sample), "{\"type\":\"sample\",\"v\":1,\"device\":\"%s\",\"boot\":\"%s\",\"seq\":%lu,\"ms\":%lu,\"x\":%.5f,\"y\":%.5f,\"z\":%.5f,\"gx\":%.3f,\"gy\":%.3f,\"gz\":%.3f,\"temp\":%.3f,\"temp_source\":\"imu_die\"}",
        deviceId, bootId, (unsigned long)sequence++, (unsigned long)now, ax, ay, az, gx, gy, gz, temperature);
      if (Serial) Serial.println(sample);
      if (tcpClient && tcpClient.connected()) tcpClient.println(sample);
    } else {
      // Never send uninitialized or stale values as a successful measurement.
      if (now - lastDisplay >= 500 && tcpClient && tcpClient.connected()) tcpClient.println("{\"type\":\"error\",\"message\":\"IMU read failed\"}");
    }
  }
  if (now - lastDisplay >= 250) {
    lastDisplay = now;
    M5.Lcd.fillScreen(BLACK);
    M5.Lcd.setTextSize(1);
    M5.Lcd.setTextColor(recording ? GREEN : CYAN, BLACK);
    M5.Lcd.setCursor(4, 4);
    M5.Lcd.print(recording ? "BADMINTON  RECORDING" : "BADMINTON  READY");
    M5.Lcd.setTextColor(WHITE, BLACK);
    M5.Lcd.setCursor(4, 23);
    M5.Lcd.print("WiFi");
    M5.Lcd.setCursor(42, 23);
    M5.Lcd.print(WiFi.status() == WL_CONNECTED ? "CONNECTED" : "CONNECTING...");
    M5.Lcd.setTextSize(2);
    M5.Lcd.setCursor(4, 38);
    if (WiFi.status() == WL_CONNECTED) M5.Lcd.printf("IP %s", WiFi.localIP().toString().c_str());
    else M5.Lcd.print("IP unavailable");
    M5.Lcd.setTextSize(1);
    M5.Lcd.setCursor(4, 67);
    M5.Lcd.printf("TCP PORT  %u", TCP_PORT);
    M5.Lcd.setCursor(4, 82);
    M5.Lcd.printf("X%+.2f  Y%+.2f  Z%+.2f", ax, ay, az);
    M5.Lcd.setCursor(4, 96);
    M5.Lcd.printf("IMU       %s", imuReady ? "OK" : "ERROR");
    M5.Lcd.setCursor(4, 108);
    M5.Lcd.printf("STREAM    %s", tcpClient && tcpClient.connected() ? "CONNECTED" : "WAITING");
    M5.Lcd.setCursor(4, 122);
    M5.Lcd.print(recording ? "REC ON   BtnA: stop" : "WiFi app: connect");
  }
  delay(1);
}
