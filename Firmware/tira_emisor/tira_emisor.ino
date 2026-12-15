/*
  tira_emisor - emisor de anuncios Bluetooth para la tira LED (Tuya Beacon)

  La placa NO calcula nada: el PC cifra la orden y le manda por USB los 31 bytes exactos
  del anuncio. La placa los emite como anuncio CONECTABLE (ADV_IND), que es lo que la tira
  exige y lo que Windows no puede producir.

  Protocolo por USB (115200 baudios, lineas de texto):
    PC -> placa :  PING                     placa -> PC :  PONG
    PC -> placa :  RAW <hex> <milisegundos> placa -> PC :  OK   (al terminar de emitir)
                                                           ERR <motivo>
  <hex> son 2 a 31 bytes en hexadecimal (sin espacios).

  Basado en las llamadas de NimBLE del firmware de referencia
  https://github.com/antifreezzz/pc-telemetry-dashboard (licencia MIT).

  Entorno probado por ese proyecto:
    - Nucleo "esp32 by Espressif Systems" 2.0.x (por ejemplo 2.0.17)
    - Libreria "NimBLE-Arduino" de h2zero, version 1.4.x (NO la 2.x)
    - Placa: "ESP32 Dev Module"
*/
#include <NimBLEDevice.h>

static const uint32_t BAUDIOS = 115200;
static const size_t MAX_ADV = 31;
static const uint32_t MS_MIN = 20;
static const uint32_t MS_MAX = 5000;

static String linea;

// ---------------------------------------------------------------- utilidades
static int valorHex(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

// Convierte "0201..." en bytes. Devuelve la cantidad de bytes, o -1 si el texto no es valido.
static int hexABytes(const String &texto, uint8_t *salida, size_t maximo) {
  size_t n = texto.length();
  if (n == 0 || (n % 2) != 0 || (n / 2) > maximo) return -1;
  for (size_t i = 0; i < n; i += 2) {
    int alto = valorHex(texto[i]);
    int bajo = valorHex(texto[i + 1]);
    if (alto < 0 || bajo < 0) return -1;
    salida[i / 2] = (uint8_t)((alto << 4) | bajo);
  }
  return (int)(n / 2);
}

// ---------------------------------------------------------------- radio
static bool emitir(const uint8_t *adv, size_t n, uint32_t ms) {
  NimBLEAdvertising *pAdv = NimBLEDevice::getAdvertising();
  pAdv->stop();
  NimBLEAdvertisementData datos;
  datos.addData((char *)adv, n);
  pAdv->setAdvertisementData(datos);
  pAdv->setAdvertisementType(BLE_GAP_CONN_MODE_UND);  // conectable, como el celular
  pAdv->setScanResponse(false);
  pAdv->setMinInterval(0x20);                          // 20 ms
  pAdv->setMaxInterval(0x40);                          // 40 ms
  bool ok = pAdv->start();
  delay(ms);
  pAdv->stop();
  return ok;
}

// ---------------------------------------------------------------- comandos
static void procesar(String l) {
  l.trim();
  if (l.length() == 0) return;

  if (l == "PING") {
    Serial.println("PONG");
    return;
  }

  if (l.startsWith("RAW ")) {
    int espacio = l.indexOf(' ', 4);
    if (espacio < 0) {
      Serial.println("ERR formato");
      return;
    }
    uint8_t adv[MAX_ADV];
    int n = hexABytes(l.substring(4, espacio), adv, MAX_ADV);
    if (n < 0) {
      Serial.println("ERR hex");
      return;
    }
    long ms = l.substring(espacio + 1).toInt();
    if (ms < (long)MS_MIN || ms > (long)MS_MAX) {
      Serial.println("ERR duracion");
      return;
    }
    Serial.println(emitir(adv, (size_t)n, (uint32_t)ms) ? "OK" : "ERR radio");
    return;
  }

  Serial.println("ERR comando");
}

// ---------------------------------------------------------------- Arduino
void setup() {
  Serial.begin(BAUDIOS);
  NimBLEDevice::init("tira");
  NimBLEDevice::setPower(ESP_PWR_LVL_P9);
  delay(200);
  Serial.println("LISTO tira_emisor v1");
}

void loop() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\n') {
      procesar(linea);
      linea = "";
    } else if (c != '\r' && linea.length() < 120) {
      linea += c;
    }
  }
}
