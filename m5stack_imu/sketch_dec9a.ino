#include <M5Unified.h>
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <BLE2902.h>

// === BLE 藍牙服務與特徵值 UUID（需與網頁端完全一致） ===
#define SERVICE_UUID        "4fafc201-1fb5-459e-8fcc-c5c9c331914b"
#define CHARACTERISTIC_UUID "beb5483e-36e1-4688-b7f5-ea07361b26a8"

BLECharacteristic *pCharacteristic;
bool deviceConnected = false;

// === 防誤觸核心參數 ===
const float ACCEL_THRESHOLD = 3.8;
const float GYRO_THRESHOLD  = 350.0;
const float MEDIUM_ACCEL_THRESHOLD = 5.0;
const float STRONG_ACCEL_THRESHOLD = 7.0;
const int   MIN_TRIGGER_COUNT = 2;
const unsigned long COOLDOWN_MS = 450;

unsigned long lastAttackTime = 0;
int triggerCounter = 0;

// 藍牙連線狀態回呼
class MyServerCallbacks: public BLEServerCallbacks {
  void onConnect(BLEServer* pServer) {
    deviceConnected = true;
    M5.Display.fillScreen(DARKGREEN);
    M5.Display.setCursor(10, 10);
    M5.Display.println("BLE Connected!");
  }
  void onDisconnect(BLEServer* pServer) {
    deviceConnected = false;
    M5.Display.fillScreen(BLACK);
    M5.Display.setCursor(10, 10);
    M5.Display.println("Disconnected.");
    M5.Display.println("Advertising...");
    BLEDevice::startAdvertising(); // 斷線後自動重新開放配對
  }
};

void setup() {
  auto cfg = M5.config();
  M5.begin(cfg);
  Serial.begin(115200);

  M5.Display.setTextSize(2);
  M5.Display.println("PoseStrike BLE");
  M5.Display.println("Waiting...");

  // 初始化藍牙裝置名稱
  BLEDevice::init("PoseStrike-M5");
  BLEDevice::setMTU(128);
  BLEServer *pServer = BLEDevice::createServer();
  pServer->setCallbacks(new MyServerCallbacks());

  BLEService *pService = pServer->createService(SERVICE_UUID);
  pCharacteristic = pService->createCharacteristic(
                      CHARACTERISTIC_UUID,
                      BLECharacteristic::PROPERTY_NOTIFY
                    );
  pCharacteristic->addDescriptor(new BLE2902());

  pService->start();
  BLEAdvertising *pAdvertising = BLEDevice::getAdvertising();
  pAdvertising->addServiceUUID(SERVICE_UUID);
  pAdvertising->setScanResponse(true);
  BLEDevice::startAdvertising();
}

// === 替換 Arduino 的 loop() 區塊 ===
void loop() {
  M5.update();
  
  float ax, ay, az;
  float gx, gy, gz;

  if (M5.Imu.getAccelData(&ax, &ay, &az) && M5.Imu.getGyroData(&gx, &gy, &gz)) {
    float totalAccel = sqrt(ax * ax + ay * ay + az * az);
    float dynAccel = abs(totalAccel - 1.0);
    float totalGyro = sqrt(gx * gx + gy * gy + gz * gz);

    unsigned long now = millis();

    // Require consecutive high-acceleration/high-rotation samples before a swing.
    if (dynAccel > ACCEL_THRESHOLD && totalGyro > GYRO_THRESHOLD) {
      if (triggerCounter < MIN_TRIGGER_COUNT) triggerCounter++;
    } else {
      triggerCounter = 0;
    }

    if (triggerCounter >= MIN_TRIGGER_COUNT && (now - lastAttackTime > COOLDOWN_MS)) {
      triggerCounter = 0;
      float peakAccel = dynAccel;
      unsigned long windowStart = millis();

      // 2. 進入 60ms 峰值捕捉視窗：持續抓取整趟揮動的最大加速度
      while (millis() - windowStart < 60) {
        if (M5.Imu.getAccelData(&ax, &ay, &az)) {
          float curAccel = abs(sqrt(ax * ax + ay * ay + az * az) - 1.0);
          if (curAccel > peakAccel) {
            peakAccel = curAccel; // 更新最高峰值
          }
        }
        delay(5);
      }

      lastAttackTime = millis();

      const char *level = "light";
      int staminaMultiplier = 1;
      if (peakAccel >= STRONG_ACCEL_THRESHOLD) {
        level = "strong";
        staminaMultiplier = 5;
      } else if (peakAccel >= MEDIUM_ACCEL_THRESHOLD) {
        level = "medium";
        staminaMultiplier = 2;
      }

      // Send peak acceleration and the stamina tier to the local game.
      String jsonPayload = "{\"event\":\"ATTACK\",\"power\":" + String(peakAccel, 2)
        + ",\"level\":\"" + level + "\",\"staminaMultiplier\":" + String(staminaMultiplier) + "}";
      Serial.println(jsonPayload);

      if (deviceConnected) {
        pCharacteristic->setValue(jsonPayload.c_str());
        pCharacteristic->notify();
      }

      M5.Display.fillScreen(RED);
      delay(50);
      M5.Display.fillScreen(deviceConnected ? DARKGREEN : BLACK);
    }
  }
  delay(10);
}