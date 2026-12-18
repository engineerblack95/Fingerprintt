/*
 * Smart Entry System ESP32 firmware (ESP32_Firmware.ino)
 * ---------------------------------------------------------------------------
 * Hardware:
 *   - ESP32 dev board
 *   - AS608 / R307 fingerprint sensor on UART2 (RX 16, TX 17)
 *   - 16x2 I2C LCD (default address 0x27)
 *   - Green / Blue / Red status LEDs
 *   - Active buzzer
 *   - Enrollment button on GPIO 4 (INPUT_PULLUP, button to GND)
 *
 * Behaviour:
 *   - Idle LCD: "Smart Entry System Ready"
 *   - Button press OR dashboard command: find the next free AS608 slot
 *     (1-127), run the two-step enrollment, store locally, then POST status
 *     "ENROLLED" to Django.
 *   - Normal scan: local match -> POST "MEMBER"; no match -> POST "UNKNOWN".
 *   - While idle, poll /api/device/commands/ for admin-triggered enrollment
 *     when the physical button is unavailable.
 *
 * Required Arduino libraries:
 *   - Adafruit Fingerprint Sensor Library
 *   - LiquidCrystal I2C
 *   - ArduinoJson (v6 or v7)
 * ---------------------------------------------------------------------------
 */

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <Wire.h>
#include <LiquidCrystal_I2C.h>
#include <Adafruit_Fingerprint.h>
#include <ArduinoJson.h>

// ==========================================
// 1. CONFIGURATION - EDIT THESE VALUES
// ==========================================
const char* WIFI_SSID = "YOUR_WIFI_NAME";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
const char* API_URL = "https://fingerprint-backend-7032.onrender.com/api/device/event/";
const char* COMMAND_POLL_URL = "https://fingerprint-backend-7032.onrender.com/api/device/commands/";
const char* COMMAND_RESULT_URL = "https://fingerprint-backend-7032.onrender.com/api/device/commands/result/";
const char* DEVICE_API_KEY = "YOUR_DEVICE_API_KEY";
const char* DEVICE_ID = "ESP32-01";
const unsigned long COMMAND_POLL_INTERVAL_MS = 3000;

// ==========================================
// 2. PIN DEFINITIONS
// ==========================================
#define RX_PIN 16
#define TX_PIN 17
#define BUZZER_PIN 13
#define GREEN_LED 25
#define BLUE_LED 26
#define RED_LED 27
#define ENROLL_BUTTON_PIN 4  // Button between GPIO 4 and GND

// ==========================================
// 3. OBJECTS & GLOBAL STATE
// ==========================================
LiquidCrystal_I2C lcd(0x27, 16, 2);
HardwareSerial mySerial(2);
Adafruit_Fingerprint finger = Adafruit_Fingerprint(&mySerial);

bool wifiReady = false;

// ==========================================
// 4. SETUP
// ==========================================
void setup() {
  Serial.begin(115200);

  pinMode(BUZZER_PIN, OUTPUT);
  pinMode(GREEN_LED, OUTPUT);
  pinMode(BLUE_LED, OUTPUT);
  pinMode(RED_LED, OUTPUT);
  pinMode(ENROLL_BUTTON_PIN, INPUT_PULLUP);
  ledsOff();
  digitalWrite(BUZZER_PIN, LOW);

  lcd.init();
  lcd.backlight();
  showMessage("Smart Entry System boot", "Starting...");

  connectWiFi();

  showMessage("Sensor init", "Please wait...");
  mySerial.begin(57600, SERIAL_8N1, RX_PIN, TX_PIN);
  finger.begin(57600);
  delay(300);

  while (!finger.verifyPassword()) {
    showMessage("Sensor Error", "Check wiring");
    Serial.println("Fingerprint sensor not found. Retrying...");
    delay(2000);
    finger.begin(57600);
  }

  Serial.println("Fingerprint sensor ready.");
  showMessage("Sensor Ready", "");
  delay(1000);
  showIdleScreen();
}

// ==========================================
// 5. MAIN LOOP
// ==========================================
void loop() {
  // Keep the WiFi link healthy without blocking normal scans.
  static unsigned long lastWifiCheck = 0;
  if (WiFi.status() != WL_CONNECTED && millis() - lastWifiCheck > 30000) {
    lastWifiCheck = millis();
    wifiReady = false;
    connectWiFi();
    showIdleScreen();
  }

  // Enrollment button has priority over normal scanning.
  if (buttonPressed()) {
    startEnrollmentProcess(0);
    return;
  }

  // Poll for a finger. Only enter the scan flow when an image is captured so
  // the idle LCD does not flicker. While no finger is present, poll Django for
  // a dashboard-triggered enrollment command (backup for the physical button).
  uint8_t p = finger.getImage();
  if (p == FINGERPRINT_NOFINGER) {
    static unsigned long lastCommandPoll = 0;
    if (WiFi.status() == WL_CONNECTED &&
        millis() - lastCommandPoll >= COMMAND_POLL_INTERVAL_MS) {
      lastCommandPoll = millis();
      const int commandId = pollEnrollmentCommand();
      if (commandId > 0) {
        showMessage("Remote enroll", "Starting...");
        delay(300);
        startEnrollmentProcess(commandId);
        lastCommandPoll = millis();
        return;
      }
    }
    delay(40);
    return;
  }
  if (p != FINGERPRINT_OK) {
    delay(100);
    return;
  }

  processScan();
  waitForFingerRemoved(4000);
  showIdleScreen();
  delay(150);
}

// ==========================================
// 6. NORMAL SCAN FLOW
// ==========================================
void processScan() {
  ledsOff();
  digitalWrite(BLUE_LED, HIGH);
  showMessage("Scanning...", "");

  uint8_t p = finger.image2Tz();
  if (p != FINGERPRINT_OK) {
    digitalWrite(BLUE_LED, LOW);
    showMessage("Image error", "Try again");
    delay(1200);
    return;
  }

  p = finger.fingerSearch();

  if (p == FINGERPRINT_OK) {
    const int matchedID = finger.fingerID;

    digitalWrite(BLUE_LED, LOW);
    digitalWrite(GREEN_LED, HIGH);
    beep(1200, 180);

    showMessage("ACCESS GRANTED", "ID: " + String(matchedID));
    sendEventToDjango("MEMBER", matchedID);

    delay(2500);
    digitalWrite(GREEN_LED, LOW);
  } else if (p == FINGERPRINT_NOTFOUND) {
    digitalWrite(BLUE_LED, LOW);
    digitalWrite(RED_LED, HIGH);
    beep(450, 800);

    showMessage("UNKNOWN PERSON", "Access denied");
    sendEventToDjango("UNKNOWN", 0);

    delay(2500);
    digitalWrite(RED_LED, LOW);
  } else {
    digitalWrite(BLUE_LED, LOW);
    showMessage("Scan error", "Try again");
    delay(1200);
  }
}

// ==========================================
// 7. ENROLLMENT FLOW
// ==========================================
void startEnrollmentProcess(int commandId) {
  ledsOff();
  digitalWrite(BLUE_LED, HIGH);
  showMessage("Finding slot...", "");

  const int nextId = findNextFreeSlot();

  if (nextId < 0) {
    digitalWrite(BLUE_LED, LOW);
    digitalWrite(RED_LED, HIGH);
    beep(400, 800);
    showMessage("Memory full", "No free slot");
    if (commandId > 0) {
      sendCommandResultToDjango(commandId, false, 0, "No free fingerprint slot on the sensor.");
    }
    delay(2500);
    digitalWrite(RED_LED, LOW);
    showIdleScreen();
    return;
  }

  Serial.print("Enrolling into AS608 slot ");
  Serial.println(nextId);

  const uint8_t result = enrollFingerprint((uint8_t)nextId);

  if (result == FINGERPRINT_OK) {
    showMessage("Syncing...", "Slot " + String(nextId));
    const bool logged = sendEventToDjango("ENROLLED", nextId);
    const bool commandReported =
      commandId <= 0 ||
      sendCommandResultToDjango(
        commandId,
        true,
        nextId,
        "Fingerprint stored in sensor slot " + String(nextId) + "."
      );
    const bool synced = logged && commandReported;

    if (synced) {
      digitalWrite(BLUE_LED, LOW);
      digitalWrite(GREEN_LED, HIGH);
      beep(1800, 350);
      showMessage("Enrolled OK!", "Cloud synced");
    } else {
      digitalWrite(BLUE_LED, LOW);
      digitalWrite(RED_LED, HIGH);
      beep(500, 500);
      showMessage("Enrolled OK!", "Cloud sync failed");
    }

    delay(2500);
    ledsOff();
    waitForFingerRemoved(3000);
  } else {
    if (commandId > 0) {
      sendCommandResultToDjango(commandId, false, 0, "Enrollment did not complete on the device.");
    }
    digitalWrite(BLUE_LED, LOW);
    digitalWrite(RED_LED, HIGH);
    beep(400, 800);
    showMessage("Enroll failed", "Try again");
    delay(2500);
    digitalWrite(RED_LED, LOW);
    waitForFingerRemoved(2000);
  }

  showIdleScreen();
}

int findNextFreeSlot() {
  for (int id = 1; id <= 127; id++) {
    const uint8_t result = finger.loadModel(id);
    if (result == FINGERPRINT_NOTFOUND) {
      return id;
    }
    delay(2);
  }
  return -1;
}

uint8_t enrollFingerprint(uint8_t id) {
  lcd.clear();
  lcdLine(0, "Enroll slot " + String(id));
  lcdLine(1, "Place finger");

  // ----- Step 1: first image -----
  uint8_t p = FINGERPRINT_NOFINGER;
  unsigned long start = millis();
  while (p != FINGERPRINT_OK && millis() - start < 20000) {
    p = finger.getImage();
    if (p == FINGERPRINT_NOFINGER) {
      delay(50);
    } else if (p != FINGERPRINT_OK) {
      delay(80);
    }
  }
  if (p != FINGERPRINT_OK) {
    showMessage("Enroll timeout", "Try again");
    return p;
  }

  p = finger.image2Tz(1);
  if (p != FINGERPRINT_OK) {
    showMessage("Image error", "Try again");
    return p;
  }

  // ----- Step 2: remove finger -----
  showMessage("Remove finger", "");
  beep(1200, 120);
  delay(1000);
  waitForFingerRemoved(8000);

  // ----- Step 3: second image -----
  showMessage("Place finger", "again");
  p = FINGERPRINT_NOFINGER;
  start = millis();
  while (p != FINGERPRINT_OK && millis() - start < 20000) {
    p = finger.getImage();
    if (p == FINGERPRINT_NOFINGER) {
      delay(50);
    } else if (p != FINGERPRINT_OK) {
      delay(80);
    }
  }
  if (p != FINGERPRINT_OK) {
    showMessage("Enroll timeout", "Try again");
    return p;
  }

  p = finger.image2Tz(2);
  if (p != FINGERPRINT_OK) {
    showMessage("Image error", "Try again");
    return p;
  }

  // ----- Step 4: combine and store -----
  showMessage("Creating model", "...");
  p = finger.createModel();

  if (p == FINGERPRINT_ENROLLMISMATCH) {
    showMessage("Fingers differ", "Try again");
    return p;
  }
  if (p != FINGERPRINT_OK) {
    showMessage("Model failed", "Try again");
    return p;
  }

  p = finger.storeModel(id);
  if (p == FINGERPRINT_OK) {
    showMessage("Enrolled OK!", "Slot " + String(id));
    beep(1800, 350);
    return FINGERPRINT_OK;
  }

  showMessage("Store failed", "Slot " + String(id));
  return p;
}

// ==========================================
// 8. DJANGO SYNC & REMOTE COMMANDS
// ==========================================
int pollEnrollmentCommand() {
  WiFiClientSecure client;
  // Render serves a valid certificate. setInsecure() avoids needing to embed
  // the CA bundle on the ESP32; traffic is still encrypted.
  client.setInsecure();

  HTTPClient http;
  http.setTimeout(2200);
  if (!http.begin(client, COMMAND_POLL_URL)) {
    Serial.println("Command poll: HTTP begin failed.");
    return 0;
  }

  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Device-API-Key", DEVICE_API_KEY);

#if defined(ARDUINOJSON_VERSION_MAJOR) && ARDUINOJSON_VERSION_MAJOR >= 7
  JsonDocument requestDoc;
#else
  StaticJsonDocument<128> requestDoc;
#endif
  requestDoc["device_id"] = DEVICE_ID;

  String payload;
  serializeJson(requestDoc, payload);

  const int httpCode = http.POST(payload);
  const String response = http.getString();
  http.end();

  if (httpCode != 200) {
    if (httpCode > 0) {
      Serial.print("Command poll -> HTTP ");
      Serial.println(httpCode);
    }
    return 0;
  }

#if defined(ARDUINOJSON_VERSION_MAJOR) && ARDUINOJSON_VERSION_MAJOR >= 7
  JsonDocument responseDoc;
#else
  StaticJsonDocument<384> responseDoc;
#endif
  if (deserializeJson(responseDoc, response)) {
    Serial.println("Command poll: invalid JSON response.");
    return 0;
  }

  JsonArray commands = responseDoc["commands"].as<JsonArray>();
  for (JsonObject command : commands) {
    const String name = command["command"] | "";
    const int commandId = command["id"] | 0;
    if (commandId > 0 && name == "ENROLL") {
      Serial.print("Dashboard enrollment command id=");
      Serial.println(commandId);
      return commandId;
    }
  }
  return 0;
}

bool sendCommandResultToDjango(int commandId, bool success, int hardwareSlot, const String& detail) {
  if (WiFi.status() != WL_CONNECTED) {
    if (!connectWiFi()) {
      Serial.println("Cannot report command result: WiFi is offline.");
      return false;
    }
  }

  WiFiClientSecure client;
  client.setInsecure();

  HTTPClient http;
  http.setTimeout(12000);
  if (!http.begin(client, COMMAND_RESULT_URL)) {
    Serial.println("Command result: HTTP begin failed.");
    return false;
  }

  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Device-API-Key", DEVICE_API_KEY);

#if defined(ARDUINOJSON_VERSION_MAJOR) && ARDUINOJSON_VERSION_MAJOR >= 7
  JsonDocument doc;
#else
  StaticJsonDocument<384> doc;
#endif
  doc["device_id"] = DEVICE_ID;
  doc["command_id"] = commandId;
  doc["success"] = success;
  if (success) {
    doc["hardware_slot"] = hardwareSlot;
  }
  doc["detail"] = detail;

  String payload;
  serializeJson(doc, payload);

  const int httpCode = http.POST(payload);
  const String response = http.getString();
  http.end();

  Serial.print("POST command result ");
  Serial.print(commandId);
  Serial.print(" -> HTTP ");
  Serial.print(httpCode);
  Serial.print(" ");
  Serial.println(response);

  return httpCode >= 200 && httpCode < 300;
}

bool sendEventToDjango(const String& status, int memberId) {
  if (WiFi.status() != WL_CONNECTED) {
    if (!connectWiFi()) {
      Serial.println("Cannot send event: WiFi is offline.");
      return false;
    }
  }

  WiFiClientSecure client;
  // Render serves a valid certificate. setInsecure() avoids needing to embed
  // the CA bundle on the ESP32; traffic is still encrypted.
  client.setInsecure();

  HTTPClient http;
  http.setTimeout(12000);
  if (!http.begin(client, API_URL)) {
    Serial.println("HTTP begin failed.");
    return false;
  }

  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Device-API-Key", DEVICE_API_KEY);

#if defined(ARDUINOJSON_VERSION_MAJOR) && ARDUINOJSON_VERSION_MAJOR >= 7
  JsonDocument doc;
#else
  StaticJsonDocument<256> doc;
#endif

  doc["device_id"] = DEVICE_ID;
  doc["status"] = status;
  doc["member_id"] = memberId;

  String payload;
  serializeJson(doc, payload);

  const int httpCode = http.POST(payload);
  const String response = http.getString();
  http.end();

  Serial.print("POST ");
  Serial.print(status);
  Serial.print(" -> HTTP ");
  Serial.print(httpCode);
  Serial.print(" ");
  Serial.println(response);

  return httpCode >= 200 && httpCode < 300;
}

// ==========================================
// 9. HELPERS
// ==========================================
bool connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) {
    wifiReady = true;
    return true;
  }

  showMessage("Connecting WiFi", "Please wait...");
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  const unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 20000) {
    delay(400);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    wifiReady = true;
    Serial.print("WiFi connected: ");
    Serial.println(WiFi.localIP());
    showMessage("WiFi Connected", WiFi.localIP().toString());
    delay(800);
    return true;
  }

  wifiReady = false;
  Serial.println("WiFi connection failed.");
  showMessage("WiFi offline", "Check network");
  delay(1200);
  return false;
}

bool buttonPressed() {
  if (digitalRead(ENROLL_BUTTON_PIN) != LOW) {
    return false;
  }

  delay(40);  // debounce
  if (digitalRead(ENROLL_BUTTON_PIN) != LOW) {
    return false;
  }

  // Wait for release so one press triggers exactly one enrollment.
  const unsigned long start = millis();
  while (digitalRead(ENROLL_BUTTON_PIN) == LOW && millis() - start < 3000) {
    delay(20);
  }
  return true;
}

void waitForFingerRemoved(unsigned long timeoutMs) {
  const unsigned long start = millis();
  while (millis() - start < timeoutMs) {
    if (finger.getImage() == FINGERPRINT_NOFINGER) {
      return;
    }
    delay(80);
  }
}

void showIdleScreen() {
  lcd.clear();
  lcdLine(0, "Smart Entry System");
  lcdLine(1, wifiReady ? "Place finger" : "WiFi offline");
}

void showMessage(const String& line1, const String& line2) {
  lcd.clear();
  lcdLine(0, line1);
  if (line2.length() > 0) {
    lcdLine(1, line2);
  }
}

void lcdLine(uint8_t row, const String& text) {
  lcd.setCursor(0, row);
  String padded = text;
  while (padded.length() < 16) {
    padded += ' ';
  }
  lcd.print(padded.substring(0, 16));
}

void ledsOff() {
  digitalWrite(GREEN_LED, LOW);
  digitalWrite(BLUE_LED, LOW);
  digitalWrite(RED_LED, LOW);
}

void beep(unsigned int frequency, unsigned long durationMs) {
  tone(BUZZER_PIN, frequency, durationMs);
}