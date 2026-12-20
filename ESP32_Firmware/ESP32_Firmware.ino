/*
 * Smart Entry System ESP32 firmware (ESP32_Firmware.ino)
 * Dual-Mode: Local Django Server + Online Render Server
 * ---------------------------------------------------------------------------
 * Hardware:
 *   - ESP32 dev board
 *   - AS608 / R307 fingerprint sensor on UART2 (RX 16, TX 17)
 *   - 16x2 I2C LCD (default address 0x27)
 *   - Green / Blue / Red status LEDs
 *   - Active buzzer
 *   - Enrollment button on GPIO 4 (INPUT_PULLUP, button to GND)
 *
 * Behaviour (updated, existing behaviour preserved):
 *   - Idle LCD: "Smart Entry is ready" / "Place finger to enter".
 *   - Physical button starts enrollment (same as before).
 *   - Dashboard admin button queues an ENROLL command. While no finger is on
 *     the sensor, the firmware polls BOTH the local server and Render. When a
 *     command is claimed, LCD says "Remote enroll" / "Place finger" and the
 *     same two-step enrollment runs. The result is reported back to the exact
 *     server that issued the command.
 *   - A finger that already exists in sensor slots 1-127 is rejected before a
 *     second enrollment can store it again.
 *   - Normal scan: a local match posts the matched slot to both servers. The
 *     server resolves the person assigned to that slot and returns the role,
 *     so the LCD shows "MEMBER ACCESS" or "VISITOR ACCESS". An unmatched finger
 *     (or a stored slot with no registered person) shows "UNKNOWN PERSON".
 *     Enrollment-only messages never appear during a normal scan.
 *   - Every event is posted to the local server first and then to Render, so
 *     BOTH dashboards capture the same real-time data when both are reachable.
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

// Custom result used only inside this firmware. It never collides with the
// Adafruit_Fingerprint status codes (0x00-0x13).
#define FINGERPRINT_ALREADY_ENROLLED 0xFE

// ==========================================
// 1. CONFIGURATION - REAL VALUES (UNCHANGED)
// ==========================================
const char* WIFI_SSID = "Infinix SMART 9";
const char* WIFI_PASSWORD = "Black9999";

// Local Django backend (PC IP). Use your PC's current Wi-Fi IPv4 address.
// If this IP changes, update these URLs and re-flash the ESP32.
const char* LOCAL_API_URL = "http://192.168.251.212:8000/api/device/event/";

// Online Render backend
const char* CLOUD_API_URL  = "https://fingerprint-backend-7032.onrender.com/api/device/event/";

// Remote enrollment command endpoints (local + cloud)
const char* LOCAL_COMMAND_POLL_URL   = "http://192.168.251.212:8000/api/device/commands/";
const char* LOCAL_COMMAND_RESULT_URL = "http://192.168.251.212:8000/api/device/commands/result/";
const char* CLOUD_COMMAND_POLL_URL   = "https://fingerprint-backend-7032.onrender.com/api/device/commands/";
const char* CLOUD_COMMAND_RESULT_URL = "https://fingerprint-backend-7032.onrender.com/api/device/commands/result/";

const char* DEVICE_API_KEY = "2ES3ry9YFm_DZPvTsy533IeCWom1TFBhuJeyqwyLCKQ";
const char* DEVICE_ID      = "ESP32-01";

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
#define ENROLL_BUTTON_PIN 4

// ==========================================
// 3. OBJECTS & GLOBAL STATE
// ==========================================
LiquidCrystal_I2C lcd(0x27, 16, 2);
HardwareSerial mySerial(2);
Adafruit_Fingerprint finger = Adafruit_Fingerprint(&mySerial);

enum CommandSource {
  SOURCE_NONE  = 0,
  SOURCE_LOCAL = 1,
  SOURCE_CLOUD = 2
};

bool wifiReady = false;
unsigned long lastWifiAttempt = 0;
const unsigned long WIFI_RETRY_INTERVAL = 30000;
int lastDuplicateSlot = 0;

// Role-aware text returned by the last successful event POST.
String accessStatus = "";
String accessRole = "";
String accessLine1 = "";
String accessLine2 = "";

// ==========================================
// 4. SETUP
// ==========================================
void setup() {
  Serial.begin(115200);
  delay(500);

  Wire.begin(21, 22);

  pinMode(BUZZER_PIN, OUTPUT);
  pinMode(GREEN_LED, OUTPUT);
  pinMode(BLUE_LED, OUTPUT);
  pinMode(RED_LED, OUTPUT);
  pinMode(ENROLL_BUTTON_PIN, INPUT_PULLUP);
  ledsOff();
  digitalWrite(BUZZER_PIN, LOW);

  Serial.println("\n--- Smart Entry System Boot ---");

  lcd.init();
  lcd.backlight();
  showMessage("Smart Entry System", "Starting...");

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
  finger.getParameters();
  Serial.print("Sensor capacity: ");
  Serial.println(finger.capacity);
  Serial.print("Stored templates: ");
  Serial.println(finger.templateCount);

  showMessage("Sensor Ready", "");
  delay(1000);
  showIdleScreen();
}

// ==========================================
// 5. MAIN LOOP
// ==========================================
void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    if (millis() - lastWifiAttempt > WIFI_RETRY_INTERVAL) {
      lastWifiAttempt = millis();
      wifiReady = false;
      connectWiFi();
      showIdleScreen();
    }
  } else {
    wifiReady = true;
  }

  // Physical button has priority, exactly as before.
  if (buttonPressed()) {
    startEnrollmentProcess(0, SOURCE_NONE);
    return;
  }

  // Poll for a finger first so scanning is never delayed by network calls.
  uint8_t p = finger.getImage();
  if (p == FINGERPRINT_NOFINGER) {
    // While idle, check both servers for a dashboard-triggered enrollment.
    static unsigned long lastCommandPoll = 0;
    if (WiFi.status() == WL_CONNECTED &&
        millis() - lastCommandPoll >= COMMAND_POLL_INTERVAL_MS) {
      lastCommandPoll = millis();

      int commandId = pollCommandsFromServer(LOCAL_COMMAND_POLL_URL, false);
      int source = SOURCE_LOCAL;

      // If local has no command, ask the deployed backend too.
      if (commandId <= 0) {
        commandId = pollCommandsFromServer(CLOUD_COMMAND_POLL_URL, true);
        source = SOURCE_CLOUD;
      }

      if (commandId > 0) {
        showMessage("Remote enroll", "Place finger");
        delay(1200);
        startEnrollmentProcess(commandId, source);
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
    showMessage("Checking...", "");

    // The server resolves this AS608 slot to a registered person and returns
    // the role-aware LCD lines. No enrollment message is shown here.
    sendEventToDjango("MEMBER", matchedID, matchedID);

    digitalWrite(BLUE_LED, LOW);
    if (accessStatus == "UNKNOWN") {
      digitalWrite(RED_LED, HIGH);
      beep(450, 800);
      showMessage(accessLine1, accessLine2);
      delay(2500);
      digitalWrite(RED_LED, LOW);
    } else {
      digitalWrite(GREEN_LED, HIGH);
      beep(1200, 180);
      if (accessLine1.length() > 0) {
        showMessage(accessLine1, accessLine2);
      } else {
        // Offline fallback preserves the previous local-match behaviour.
        showMessage("ACCESS GRANTED", "ID: " + String(matchedID));
      }
      delay(2500);
      digitalWrite(GREEN_LED, LOW);
    }
  } else if (p == FINGERPRINT_NOTFOUND) {
    digitalWrite(BLUE_LED, LOW);
    digitalWrite(RED_LED, HIGH);
    beep(450, 800);
    showMessage("UNKNOWN PERSON", "Access denied");
    sendEventToDjango("UNKNOWN", 0, 0);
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
void startEnrollmentProcess(int commandId, int commandSource) {
  ledsOff();
  digitalWrite(BLUE_LED, HIGH);

  if (commandId > 0) {
    // Admin pressed the button on the dashboard.
    showMessage("Remote enroll", "Place finger");
    delay(1200);
  }

  showMessage("Finding slot...", "");
  const int nextId = findNextFreeSlot();

  if (nextId < 0) {
    digitalWrite(BLUE_LED, LOW);
    digitalWrite(RED_LED, HIGH);
    beep(400, 800);
    showMessage("Memory full", "No free slot");
    sendCommandResult(commandSource, commandId, false, 0,
                      "No free fingerprint slot on the sensor.");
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

    // Post to local AND cloud so both projects capture the enrollment.
    const bool synced = sendEventToDjango("ENROLLED", nextId, nextId);

    if (synced) {
      const bool commandReported = sendCommandResult(
        commandSource,
        commandId,
        true,
        nextId,
        "Fingerprint stored in sensor slot " + String(nextId) + "."
      );

      if (commandReported) {
        digitalWrite(BLUE_LED, LOW);
        digitalWrite(GREEN_LED, HIGH);
        beep(1800, 350);
        showMessage("Enrolled OK!", "Cloud synced");
      } else {
        // The fingerprint is stored and the server recorded it, but the
        // command result could not be sent back to the source server.
        digitalWrite(BLUE_LED, LOW);
        digitalWrite(RED_LED, HIGH);
        beep(500, 500);
        showMessage("Enrolled OK!", "Result failed");
      }
    } else {
      // Do not leave an orphan fingerprint in the sensor when no server
      // recorded it. Free the slot so it can be enrolled again.
      const uint8_t deleteResult = finger.deleteModel((uint8_t)nextId);
      Serial.print("Sync failed, delete slot ");
      Serial.print(nextId);
      Serial.print(" -> ");
      Serial.println(deleteResult == FINGERPRINT_OK ? "deleted" : "delete failed");

      sendCommandResult(
        commandSource,
        commandId,
        false,
        0,
        "Fingerprint captured but not saved to server. Slot was freed; try again."
      );

      digitalWrite(BLUE_LED, LOW);
      digitalWrite(RED_LED, HIGH);
      beep(400, 800);
      if (deleteResult == FINGERPRINT_OK) {
        showMessage("Enroll failed", "Slot freed");
      } else {
        showMessage("Enroll failed", "Slot " + String(nextId) + " used");
      }
    }

    delay(2500);
    ledsOff();
    waitForFingerRemoved(3000);
  } else {
    String detail = "Enrollment did not complete on the device.";
    if (result == FINGERPRINT_ALREADY_ENROLLED) {
      detail = "This finger is already enrolled in slot " +
               String(lastDuplicateSlot) + ".";
      showMessage("Already enrolled", "Slot " + String(lastDuplicateSlot));
    } else if (result == FINGERPRINT_ENROLLMISMATCH) {
      detail = "The two fingerprints did not match.";
      showMessage("Fingers differ", "Try again");
    }

    sendCommandResult(commandSource, commandId, false, 0, detail);

    digitalWrite(BLUE_LED, LOW);
    digitalWrite(RED_LED, HIGH);
    beep(400, 800);
    delay(2500);
    digitalWrite(RED_LED, LOW);
    waitForFingerRemoved(2000);
  }

  showIdleScreen();
}

int findNextFreeSlot() {
  for (int id = 1; id <= 127; id++) {
    const uint8_t result = finger.loadModel(id);
    if (result == FINGERPRINT_NOTFOUND || result == 0x0C) {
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

  uint8_t p = FINGERPRINT_NOFINGER;
  unsigned long start = millis();
  while (p != FINGERPRINT_OK && millis() - start < 20000) {
    p = finger.getImage();
    if (p == FINGERPRINT_NOFINGER) delay(50);
    else if (p != FINGERPRINT_OK) delay(80);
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

  // Duplicate guard: a finger already stored in any slot must not be enrolled
  // a second time. fingerSearch() searches buffer 1 against all templates.
  lastDuplicateSlot = 0;
  const uint8_t duplicateCheck = finger.fingerSearch();
  if (duplicateCheck == FINGERPRINT_OK) {
    lastDuplicateSlot = finger.fingerID;
    showMessage("Already enrolled", "Slot " + String(lastDuplicateSlot));
    beep(300, 150);
    return FINGERPRINT_ALREADY_ENROLLED;
  }

  showMessage("Remove finger", "");
  beep(1200, 120);
  delay(1000);
  waitForFingerRemoved(8000);

  showMessage("Place finger", "again");
  p = FINGERPRINT_NOFINGER;
  start = millis();
  while (p != FINGERPRINT_OK && millis() - start < 20000) {
    p = finger.getImage();
    if (p == FINGERPRINT_NOFINGER) delay(50);
    else if (p != FINGERPRINT_OK) delay(80);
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
// 8. DJANGO SYNC + REMOTE COMMANDS
// ==========================================
int httpPostJson(const char* url, bool secure, const String& payload,
                 unsigned long timeoutMs, String* response) {
  HTTPClient http;
  http.setTimeout(timeoutMs);
  int code = 0;

  if (secure) {
    WiFiClientSecure client;
    // Render presents a valid certificate; setInsecure() avoids shipping a CA
    // bundle on the ESP32 while keeping the traffic encrypted.
    client.setInsecure();
    client.setTimeout(timeoutMs);
    if (!http.begin(client, url)) {
      Serial.println("HTTPS begin failed");
      return 0;
    }
  } else {
    WiFiClient client;
    client.setTimeout(timeoutMs);
    if (!http.begin(client, url)) {
      Serial.println("HTTP begin failed");
      return 0;
    }
  }

  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Device-API-Key", DEVICE_API_KEY);
  code = http.POST(payload);
  if (response != nullptr) {
    *response = http.getString();
  }
  http.end();
  return code;
}

bool postToEndpoint(const char* url, bool secure, const String& payload,
                     String& response) {
  const int code = httpPostJson(
    url, secure, payload, secure ? 30000 : 5000, &response
  );

  Serial.print(secure ? "CLOUD POST -> HTTP " : "LOCAL POST -> HTTP ");
  Serial.print(code);
  Serial.print(" ");
  Serial.println(response);

  return code >= 200 && code < 300;
}

void applyEventResponse(const String& response) {
  accessStatus = "";
  accessRole = "";
  accessLine1 = "";
  accessLine2 = "";

  if (response.length() == 0) return;

#if defined(ARDUINOJSON_VERSION_MAJOR) && ARDUINOJSON_VERSION_MAJOR >= 7
  JsonDocument doc;
#else
  DynamicJsonDocument doc(2048);
#endif
  if (deserializeJson(doc, response)) {
    Serial.println("Event response: invalid JSON.");
    return;
  }

  accessStatus = doc["status"] | "";
  accessRole = doc["role"] | "";
  accessLine1 = doc["lcd_line1"] | "";
  accessLine2 = doc["lcd_line2"] | "";
}

bool sendEventToDjango(const String& status, int memberId, int hardwareSlot) {
  if (WiFi.status() != WL_CONNECTED) {
    if (!connectWiFi()) {
      Serial.println("Cannot send event: WiFi is offline.");
      return false;
    }
  }

#if defined(ARDUINOJSON_VERSION_MAJOR) && ARDUINOJSON_VERSION_MAJOR >= 7
  JsonDocument doc;
#else
  StaticJsonDocument<256> doc;
#endif
  doc["device_id"] = DEVICE_ID;
  doc["status"] = status;
  doc["member_id"] = memberId;
  if (hardwareSlot > 0) {
    doc["hardware_slot"] = hardwareSlot;
  }

  String payload;
  serializeJson(doc, payload);

  // Send to BOTH servers. The old "local first, otherwise cloud" behaviour
  // meant the deployed project missed events whenever the PC was online.
  String localResponse;
  String cloudResponse;
  Serial.println("Trying LOCAL server...");
  const bool localOk = postToEndpoint(
    LOCAL_API_URL, false, payload, localResponse
  );

  Serial.println("Trying CLOUD server...");
  const bool cloudOk = postToEndpoint(
    CLOUD_API_URL, true, payload, cloudResponse
  );

  // Use the first successful server's role text. Local wins when reachable;
  // the deployed dashboard still receives every event either way.
  if (localOk) {
    applyEventResponse(localResponse);
  } else if (cloudOk) {
    applyEventResponse(cloudResponse);
  }

  if (!localOk && !cloudOk) {
    Serial.println("Both Local and Cloud failed.");
  }
  return localOk || cloudOk;
}

int pollCommandsFromServer(const char* url, bool secure) {
  if (WiFi.status() != WL_CONNECTED) {
    if (!connectWiFi()) return 0;
  }

#if defined(ARDUINOJSON_VERSION_MAJOR) && ARDUINOJSON_VERSION_MAJOR >= 7
  JsonDocument requestDoc;
#else
  StaticJsonDocument<128> requestDoc;
#endif
  requestDoc["device_id"] = DEVICE_ID;

  String payload;
  serializeJson(requestDoc, payload);

  String response;
  const int code = httpPostJson(
    url, secure, payload, secure ? 3500 : 1500, &response
  );
  if (code != 200) {
    if (code > 0) {
      Serial.print("Command poll -> HTTP ");
      Serial.println(code);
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
      Serial.println(
        (secure ? "CLOUD" : "LOCAL") + String(" enrollment command id=") +
        String(commandId)
      );
      return commandId;
    }
  }
  return 0;
}

bool sendCommandResult(int source, int commandId, bool success,
                       int hardwareSlot, const String& detail) {
  if (source == SOURCE_NONE || commandId <= 0) {
    // Physical button press: nothing to report to a dashboard.
    return true;
  }

  const char* url = (source == SOURCE_LOCAL)
                      ? LOCAL_COMMAND_RESULT_URL
                      : CLOUD_COMMAND_RESULT_URL;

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

  String response;
  const int code = httpPostJson(
    url, source == SOURCE_CLOUD, payload,
    source == SOURCE_CLOUD ? 12000 : 5000, &response
  );

  Serial.print("Command result -> HTTP ");
  Serial.print(code);
  Serial.print(" ");
  Serial.println(response);
  return code >= 200 && code < 300;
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
  WiFi.disconnect(true);
  delay(100);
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
  if (digitalRead(ENROLL_BUTTON_PIN) != LOW) return false;
  delay(40);
  if (digitalRead(ENROLL_BUTTON_PIN) != LOW) return false;
  const unsigned long start = millis();
  while (digitalRead(ENROLL_BUTTON_PIN) == LOW && millis() - start < 3000) {
    delay(20);
  }
  return true;
}

void waitForFingerRemoved(unsigned long timeoutMs) {
  const unsigned long start = millis();
  while (millis() - start < timeoutMs) {
    if (finger.getImage() == FINGERPRINT_NOFINGER) return;
    delay(80);
  }
}

void showIdleScreen() {
  lcd.clear();
  lcdLine(0, "Smart Entry is ready");
  lcdLine(1, wifiReady ? "Place finger to enter" : "WiFi offline");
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
