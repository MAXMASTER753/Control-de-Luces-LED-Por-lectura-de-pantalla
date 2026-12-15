"""
Control de la tira LED "Luces del PC" (Tuya Beacon) desde Windows.

La tira no acepta conexiones: recibe ordenes cifradas dentro de anuncios Bluetooth.
Este modulo cifra las ordenes con la clave local de la tira y las emite como
anuncios con el adaptador Bluetooth del PC (API WinRT de Windows).

Protocolo (descifrado a partir de la captura de la app Tuya; el cifrado y el
formato coinciden con la implementacion de referencia "tuya-beacon-esphome"):
  anuncio  = Flags 02 01 01 | Nombre (base64 de la MAC) | UUID de 128 bits = 16 bytes cifrados
  cifrado  = XXTEA big-endian (19 rondas), clave = clave local en ASCII
  claro    = [op=07][marca=9C][seq 3 bytes][cuerpo 9 bytes][crc8 de bytes 1..13][00]
  cuerpo   = encender/apagar: 01 01 01 vv      color: 0B 00 04 HH HH SS VV  (S y V en 0..100)

Uso (desde la carpeta principal, NO desde dentro de Control):
    python -m Control.tira_beacon verificar          # comprueba el cifrado contra tu captura
    python -m Control.tira_beacon emitir-prueba      # emite un anuncio de prueba 20 s
    python -m Control.tira_beacon escuchar           # aprende el contador moviendo la tira desde la app
    python -m Control.tira_beacon paquete rojo       # datos para armar el anuncio a mano (nRF Connect)
    python -m Control.tira_beacon contador 0x07C840  # fija a mano el contador actual

Para emitir con una placa ESP32 (la forma que funciona) agrega  --puerto auto  o  --puerto COM5:
    python -m Control.tira_beacon test --puerto auto
    python -m Control.tira_beacon pantalla --puerto auto
    python -m Control.tira_beacon test               # prueba encendido, rojo, verde, azul
    python -m Control.tira_beacon encender | apagar
    python -m Control.tira_beacon color 255 0 0 [--brillo 100]
    python -m Control.tira_beacon pantalla [--dwell 0.6]
"""
import argparse
import asyncio
import base64
import colorsys
import json
import struct
import sys
import threading
import time
import uuid
from pathlib import Path

MAC = "DC:23:4E:7D:B2:7E"
DEVICES_JSON = Path(__file__).with_name("Devide 1") / "devices.json"
ESTADO_JSON = Path(__file__).with_name("estado_tira.json")

NOMBRE = base64.b64encode(bytes.fromhex(MAC.replace(":", ""))).decode()   # "3CNOfbJ+"
OP_DP = 0x07
MARCA = 0x9C                 # marca de trama de ESTA tira (la vimos en la captura)
SEQ_SEMILLA = 0x077A35       # ultimo contador aceptado visto en la captura
VENTANA_ARRANQUE = 128       # contadores que se barren en el primer envio
DWELL_BARRIDO = 0.25         # s por contador durante el barrido
DWELL_COMANDO = 0.6          # s que se mantiene cada anuncio (emisor de Windows)
DWELL_SERIE = 0.35           # s que se mantiene cada anuncio (placa ESP32)
PUERTO_TIRA = "auto"          # puerto de la placa para la interfaz y para luz_dual ('auto' o 'COM5')
# Esta tira tiene los cables verde y azul intercambiados de fabrica: lo que se manda como
# verde (120) se ve azul y viceversa. Con True se refleja el tono (120 <-> 240) para corregirlo.
CABLES_VERDE_AZUL_INTERCAMBIADOS = True

# --------------------------------------------------------------------------
# Cifrado (XXTEA big-endian, 19 rondas) y CRC
# --------------------------------------------------------------------------
_DELTA = 0x9E3779B9
_M = 0xFFFFFFFF


def _mx(z, y, s, k, p, e):
    return ((((z >> 5) ^ (y << 2)) + ((y >> 3) ^ (z << 4))) ^ ((s ^ y) + (k[(p & 3) ^ e] ^ z))) & _M


def xxtea_cifrar(bloque, clave):
    v, k = list(struct.unpack(">4I", bloque)), struct.unpack(">4I", clave)
    s, z = 0, v[3]
    for _ in range(19):
        s = (s + _DELTA) & _M
        e = (s >> 2) & 3
        for p in range(4):
            v[p] = (v[p] + _mx(z, v[(p + 1) & 3], s, k, p, e)) & _M
            z = v[p]
    return struct.pack(">4I", *v)


def xxtea_descifrar(bloque, clave):
    v, k = list(struct.unpack(">4I", bloque)), struct.unpack(">4I", clave)
    s = (19 * _DELTA) & _M
    y = v[0]
    for _ in range(19):
        e = (s >> 2) & 3
        for p in range(3, 0, -1):
            v[p] = (v[p] - _mx(v[p - 1], y, s, k, p, e)) & _M
            y = v[p]
        v[0] = (v[0] - _mx(v[3], y, s, k, 0, e)) & _M
        y = v[0]
        s = (s - _DELTA) & _M
    return struct.pack(">4I", *v)


def crc8(datos):
    crc = 0
    for b in datos:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


# --------------------------------------------------------------------------
# Tramas
# --------------------------------------------------------------------------
def cuerpo_encendido(encendido):
    return bytes([0x01, 0x01, 0x01, 1 if encendido else 0])


def cuerpo_color(h, s, v):
    """h 0..360, s 0..100, v 1..100"""
    return bytes([0x0B, 0x00, 0x04]) + struct.pack(">H", h) + bytes([s, v])


def corregir_tono(h):
    """Tono (0..360) que hay que mandar para que la tira MUESTRE el tono h."""
    return (360 - h) % 360 if CABLES_VERDE_AZUL_INTERCAMBIADOS else h


def construir_trama(clave, seq, cuerpo, op=OP_DP, marca=MARCA):
    claro = bytearray(16)
    claro[0], claro[1] = op, marca
    claro[2:5] = (seq & 0xFFFFFF).to_bytes(3, "big")
    claro[5:5 + len(cuerpo)] = cuerpo
    claro[14] = crc8(claro[1:14])
    return xxtea_cifrar(bytes(claro), clave)


def leer_trama(clave, cifrado):
    claro = xxtea_descifrar(cifrado, clave)
    if crc8(claro[1:14]) != claro[14]:
        return None
    return {"op": claro[0], "marca": claro[1], "seq": int.from_bytes(claro[2:5], "big"), "cuerpo": claro[5:14]}


def describir(cuerpo):
    if cuerpo[:3] == b"\x01\x01\x01":
        return "ENCENDER" if cuerpo[3] else "APAGAR"
    if cuerpo[:3] == b"\x0b\x00\x04":
        return f"COLOR tono={struct.unpack('>H', cuerpo[3:5])[0]} saturacion={cuerpo[5]} brillo={cuerpo[6]}"
    return f"otro: {cuerpo.hex()}"


def anuncio_bytes(cifrado):
    """Bytes exactos que deben salir al aire."""
    nombre = NOMBRE.encode()
    return bytes([2, 1, 1, len(nombre) + 1, 9]) + nombre + bytes([0x11, 0x07]) + cifrado


# Capturas reales de la app Tuya: (accion, contador, cuerpo, cifrado observado)
VECTORES = [
    ("apagar", 0x077A2E, cuerpo_encendido(False), "7F4CFC93AAC31E7DE647ADBB820EDED7"),
    ("encender", 0x077A2F, cuerpo_encendido(True), "2F1891565BC5C9A8C821497A2EE4341D"),
    ("rojo", 0x077A30, cuerpo_color(0, 100, 100), "E56C8549975B9580E97017993A021363"),
    ("verde", 0x077A31, cuerpo_color(120, 100, 100), "E5DDED084531C84F15587309D3460EA7"),
    ("azul", 0x077A32, cuerpo_color(240, 100, 100), "4F2F7DEE16D1AC79C30AA96CFF3A8D83"),
    ("brillo minimo", 0x077A34, cuerpo_color(0, 100, 1), "29527F5957FDBFFB21285F3F2332AE36"),
    ("brillo maximo", 0x077A35, cuerpo_color(0, 100, 100), "BBA6526E43035737CB0F8A83D5DAE8F3"),
]


def cargar_clave():
    if not DEVICES_JSON.exists():
        sys.exit(f"No encuentro {DEVICES_JSON}.")
    for d in json.loads(DEVICES_JSON.read_text(encoding="utf-8")):
        if str(d.get("mac", "")).upper() == MAC:
            clave = d["key"].encode()
            if len(clave) != 16:
                sys.exit("La clave local de la tira no tiene 16 caracteres.")
            return clave
    sys.exit(f"En devices.json no esta la tira {MAC}.")


# --------------------------------------------------------------------------
# Estado (contador anti-repeticion)
# --------------------------------------------------------------------------
def cargar_estado():
    try:
        e = json.loads(ESTADO_JSON.read_text(encoding="utf-8"))
        return {"seq": int(e["seq"]) & 0xFFFFFF, "sincronizado": bool(e["sincronizado"])}
    except Exception:
        return {"seq": SEQ_SEMILLA, "sincronizado": False}


def guardar_estado(estado):
    try:
        ESTADO_JSON.write_text(json.dumps(estado), encoding="utf-8")
    except OSError:
        pass


def adoptar_contador(estado, seq):
    """Los contadores solo avanzan: un valor menor al conocido (por ejemplo un paquete de
    prueba viejo) se ignora. Devuelve True si el estado cambio."""
    if seq > estado["seq"] or (not estado["sincronizado"] and seq == estado["seq"]):
        estado["seq"] = seq & 0xFFFFFF
        estado["sincronizado"] = True
        return True
    return False


# --------------------------------------------------------------------------
# Emision por Bluetooth (Windows / WinRT)
# --------------------------------------------------------------------------
class Emisor:
    """Emite anuncios con la API WinRT de Windows.

    Algunas versiones de la libreria winrt de Python no pueden asignar el campo
    "flags", asi que hay dos formas de armar el anuncio y se usa la primera que funcione:
      - "propiedades": nombre y UUID como propiedades (flags si es posible)
      - "secciones":   nombre y UUID como secciones de datos en bruto
    """

    def __init__(self, sin_nombre=False):
        try:
            from winrt.windows.devices.bluetooth import advertisement as ns
        except ImportError:
            sys.exit("Emitir anuncios solo funciona en Windows con bleak instalado (pip install bleak).")
        self._ns = ns
        self._modo = None
        self._modos = ["solo_uuid_propiedad", "solo_uuid_seccion"] if sin_nombre else ["propiedades", "secciones"]

    def _crear_propiedades(self, cifrado):
        ns = self._ns
        adv = ns.BluetoothLEAdvertisement()
        try:
            adv.flags = ns.BluetoothLEAdvertisementFlags.LIMITED_DISCOVERABLE_MODE
        except (NotImplementedError, TypeError, ValueError, AttributeError):
            pass   # esta version de winrt no puede asignar flags: Windows decide
        adv.local_name = NOMBRE
        adv.service_uuids.append(uuid.UUID(int=int.from_bytes(cifrado, "little")))
        return ns.BluetoothLEAdvertisementPublisher(adv)

    def _crear_secciones(self, cifrado):
        from winrt.windows.storage.streams import DataWriter

        ns = self._ns

        def buffer(datos):
            escritor = DataWriter()
            escritor.write_bytes(datos)
            return escritor.detach_buffer()

        adv = ns.BluetoothLEAdvertisement()
        adv.data_sections.append(ns.BluetoothLEAdvertisementDataSection(0x09, buffer(NOMBRE.encode())))
        adv.data_sections.append(ns.BluetoothLEAdvertisementDataSection(0x07, buffer(cifrado)))
        return ns.BluetoothLEAdvertisementPublisher(adv)

    def _crear_solo_uuid_propiedad(self, cifrado):
        ns = self._ns
        adv = ns.BluetoothLEAdvertisement()
        adv.service_uuids.append(uuid.UUID(int=int.from_bytes(cifrado, "little")))
        return ns.BluetoothLEAdvertisementPublisher(adv)

    def _crear_solo_uuid_seccion(self, cifrado):
        from winrt.windows.storage.streams import DataWriter

        ns = self._ns
        escritor = DataWriter()
        escritor.write_bytes(cifrado)
        adv = ns.BluetoothLEAdvertisement()
        adv.data_sections.append(ns.BluetoothLEAdvertisementDataSection(0x07, escritor.detach_buffer()))
        return ns.BluetoothLEAdvertisementPublisher(adv)

    async def emitir(self, cifrado, duracion):
        ns = self._ns
        errores = []
        for modo in ([self._modo] if self._modo else self._modos):
            try:
                pub = getattr(self, f"_crear_{modo}")(cifrado)
                pub.start()
            except Exception as exc:
                errores.append(f"{modo}: {type(exc).__name__}: {exc}")
                continue
            await asyncio.sleep(0.15)
            if pub.status == ns.BluetoothLEAdvertisementPublisherStatus.ABORTED:
                errores.append(f"{modo}: el adaptador aborto la emision (puede no admitir modo periferico)")
                try:
                    pub.stop()
                except Exception:
                    pass
                continue
            if self._modo is None:
                self._modo = modo
                print(f"(forma de emision que funciona en tu PC: {modo})")
            await asyncio.sleep(max(0.0, duracion - 0.15))
            pub.stop()
            return
        raise RuntimeError(
            "No se pudo emitir el anuncio:\n  " + "\n  ".join(errores) +
            "\n\nCausa probable: Windows no deja que las aplicaciones emitan el NOMBRE ni los FLAGS "
            "del anuncio, y esta tira los espera. Prueba --sin-nombre, el comando 'paquete' "
            "(con nRF Connect en el celular) o un emisor externo (ESP32)."
        )


class ErrorPlaca(RuntimeError):
    """La placa ESP32 no esta disponible o no responde."""


class EmisorSerie:
    """Emite los anuncios con una placa ESP32 conectada por USB (programa: Firmware/tira_emisor).

    La placa emite exactamente los 31 bytes del celular (flags + nombre + UUID cifrado) como
    anuncio conectable, que es lo que la tira exige y Windows no puede producir."""

    VIDS = {0x10C4: "CP210x", 0x1A86: "CH340", 0x0403: "FTDI", 0x303A: "Espressif"}

    def __init__(self, puerto=PUERTO_TIRA, notificar=print):
        self._pedido = puerto
        self._notificar = notificar
        self._ser = None
        self.puerto = None
        self._candado = threading.Lock()     # un solo comando a la vez sobre el puerto
        self._abrir()

    def _abrir(self):
        try:
            import serial
            from serial.tools import list_ports
        except ImportError as exc:
            raise ErrorPlaca("Falta pyserial: pip install pyserial") from exc
        puerto = self._pedido
        if puerto.lower() == "auto":
            candidatos = [p for p in list_ports.comports() if p.vid in self.VIDS]
            if not candidatos:
                disponibles = ", ".join(p.device for p in list_ports.comports()) or "ninguno"
                raise ErrorPlaca(f"No encuentro la placa. Puertos disponibles: {disponibles}. Usa --puerto COMx.")
            puerto = candidatos[0].device
        try:
            self._ser = serial.Serial(puerto, 115200, timeout=0.2)
        except (serial.SerialException, OSError) as exc:
            raise ErrorPlaca(f"No pude abrir {puerto}: {exc}") from exc
        self.puerto = puerto
        self._saludar()

    def _saludar(self):
        """Al abrir el puerto muchas placas se reinician: se espera a que contesten."""
        fin = time.monotonic() + 8
        ultimo = 0.0
        while time.monotonic() < fin:
            if time.monotonic() - ultimo > 0.5:
                self._ser.write(b"PING\n")
                ultimo = time.monotonic()
            if self._ser.readline().decode(errors="ignore").strip() == "PONG":
                self._notificar(f"Placa lista en {self.puerto}.")
                return
        self.cerrar()
        raise ErrorPlaca(f"La placa de {self.puerto} no responde. Revisa que tenga cargado el programa tira_emisor.")

    def _enviar(self, linea, duracion):
        with self._candado:
            try:
                self._ser.reset_input_buffer()
                self._ser.write(linea.encode())
                fin = time.monotonic() + duracion + 3
                while time.monotonic() < fin:
                    respuesta = self._ser.readline().decode(errors="ignore").strip()
                    if respuesta == "OK":
                        return
                    if respuesta.startswith("ERR"):
                        raise ErrorPlaca(f"La placa respondio: {respuesta}")
            except ErrorPlaca:
                raise
            except Exception as exc:          # cable desconectado, puerto cerrado, etc.
                raise ErrorPlaca(f"Fallo del puerto serie: {exc}") from exc
        raise ErrorPlaca("La placa no respondio a tiempo.")

    async def emitir(self, cifrado, duracion):
        linea = f"RAW {anuncio_bytes(cifrado).hex().upper()} {int(duracion * 1000)}\n"
        await asyncio.get_running_loop().run_in_executor(None, self._enviar, linea, duracion)

    def reabrir(self):
        self.cerrar()
        self._abrir()

    def cerrar(self):
        try:
            if self._ser is not None:
                self._ser.close()
        except Exception:
            pass


def crear_emisor(a):
    if a.puerto:
        try:
            return EmisorSerie(a.puerto)
        except ErrorPlaca as exc:
            sys.exit(str(exc))
    return Emisor(a.sin_nombre)


class Tira:
    def __init__(self, emisor, dwell=DWELL_COMANDO, ventana=VENTANA_ARRANQUE, notificar=print):
        self.clave = cargar_clave()
        self.emisor = emisor
        self.dwell = dwell
        self.ventana = ventana
        self.notificar = notificar
        self.estado = cargar_estado()
        self._candado = asyncio.Lock()       # las ordenes salen de una en una, con contadores seguidos

    async def enviar(self, cuerpo, debe_detener=None):
        async with self._candado:
            e = self.estado
            if not e["sincronizado"]:
                self.notificar(f"Tira: sincronizando el contador (~{self.ventana * DWELL_BARRIDO:.0f} s)...")
                for s in range(e["seq"] + 1, e["seq"] + 1 + self.ventana):
                    if debe_detener is not None and debe_detener():
                        return                       # interrumpido: el estado queda sin sincronizar
                    await self.emisor.emitir(construir_trama(self.clave, s, cuerpo), DWELL_BARRIDO)
                e["seq"] = (e["seq"] + self.ventana) & 0xFFFFFF
                e["sincronizado"] = True
                guardar_estado(e)
            else:
                s = (e["seq"] + 1) & 0xFFFFFF
                e["seq"] = s                         # primero se avanza: si se cancela a medias, no se repite
                guardar_estado(e)
                await self.emisor.emitir(construir_trama(self.clave, s, cuerpo), self.dwell)

    async def encender(self, valor=True):
        await self.enviar(cuerpo_encendido(valor))

    async def color_rgb(self, rgb, brillo=1.0):
        h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
        await self.enviar(cuerpo_color(corregir_tono(int(round(h * 360)) % 361), int(round(s * 100)),
                                       max(1, min(100, int(round(v * brillo * 100))))))


# --------------------------------------------------------------------------
# Comandos
# --------------------------------------------------------------------------
def cmd_verificar():
    clave = cargar_clave()
    todo_ok = True
    print("Comprobando el cifrado contra los comandos reales de la app Tuya:\n")
    for nombre, seq, cuerpo, esperado in VECTORES:
        obtenido = construir_trama(clave, seq, cuerpo).hex().upper()
        ok = obtenido == esperado
        todo_ok &= ok
        print(f"  {nombre:<14} contador 0x{seq:06X}  {'COINCIDE' if ok else 'NO COINCIDE'}")
    print("\nRESULTADO:", "el cifrado es correcto." if todo_ok else "hay una diferencia; no sigas.")
    return todo_ok


async def cmd_emitir_prueba(emisor):
    clave = cargar_clave()
    cifrado = construir_trama(clave, 1, cuerpo_encendido(True))   # contador viejo: la tira lo ignora
    esperado = anuncio_bytes(cifrado)
    print("Emitiendo 20 s. Deberias ver en nRF Connect (SCANNER > RAW) estas dos partes:")
    print("  nombre + UUID :", esperado[3:].hex().upper())
    print("  (el celular ademas pone 020101 al inicio; Windows puede omitirlo)")
    print("Busca un dispositivo con nombre", NOMBRE, "o sin nombre.")
    await emisor.emitir(cifrado, 20)


ACCIONES = {
    "apagar": cuerpo_encendido(False),
    "encender": cuerpo_encendido(True),
    "rojo": cuerpo_color(0, 100, 100),
    "verde": cuerpo_color(120, 100, 100),
    "azul": cuerpo_color(240, 100, 100),
    "blanco": cuerpo_color(0, 0, 100),
}


def cmd_paquete(accion, seq):
    """Imprime los datos para armar el anuncio a mano (por ejemplo con nRF Connect)."""
    if accion not in ACCIONES:
        sys.exit("Acciones: " + ", ".join(ACCIONES))
    clave = cargar_clave()
    estado = cargar_estado()
    s = seq if seq is not None else (estado["seq"] + 1) & 0xFFFFFF
    cifrado = construir_trama(clave, s, ACCIONES[accion])
    if seq is None:
        if estado["sincronizado"]:
            estado["seq"] = s            # cada paquete nuevo usa un contador nuevo
            guardar_estado(estado)
        else:
            print("AVISO: el contador no esta sincronizado. Si usaste la app Tuya despues de la captura,")
            print("       la tira puede ignorar este paquete. Ejecuta antes: python -m Control.tira_beacon escuchar\n")
    print(f"Accion: {accion}   contador: 0x{s:06X}")
    if seq is None and not estado["sincronizado"]:
        print("AVISO: el contador no esta sincronizado; la tira lo ignorara. Usa 'escuchar' o --seq.")
    print("Para nRF Connect (pestana ADVERTISER) crea un anuncio con estos registros:")
    print("  1) Flags                          : LE Limited Discoverable (valor 0x01)")
    print(f"  2) Complete Local Name            : {NOMBRE}")
    print(f"  3) Complete list of 128-bit UUIDs : {uuid.UUID(int=int.from_bytes(cifrado, 'little'))}")
    print("Bytes que deben salir al aire:", anuncio_bytes(cifrado).hex().upper())


async def cmd_escuchar(segundos, informar=print):
    from bleak import BleakScanner

    clave = cargar_clave()
    estado = cargar_estado()
    ultimo = {"seq": None}

    def al_detectar(_dispositivo, datos):
        for u in datos.service_uuids:
            if len(u) != 36 or u.lower().endswith("-0000-1000-8000-00805f9b34fb"):
                continue
            t = leer_trama(clave, uuid.UUID(u).int.to_bytes(16, "little"))
            if t and t["marca"] == MARCA and t["op"] in (3, 7):
                if t["seq"] != ultimo["seq"]:
                    ultimo["seq"] = t["seq"]
                    informar(f"  comando detectado: contador 0x{t['seq']:06X}  {describir(t['cuerpo'])}")
                if adoptar_contador(estado, t["seq"]):
                    guardar_estado(estado)       # se guarda al instante: Ctrl+C no lo pierde

    informar(f"Escuchando {segundos} s. Mueve la tira desde la app Tuya (por ejemplo apagala y enciendela).")
    async with BleakScanner(detection_callback=al_detectar):
        await asyncio.sleep(segundos)
    if ultimo["seq"] is None:
        informar("No se detecto ningun comando.")
    else:
        informar(f"Contador actual guardado: 0x{estado['seq']:06X}")


def cmd_contador(valor):
    estado = cargar_estado()
    estado.update(seq=int(valor, 0) & 0xFFFFFF, sincronizado=True)
    guardar_estado(estado)
    print(f"Contador fijado en 0x{estado['seq']:06X}. El siguiente comando usara 0x{(estado['seq'] + 1) & 0xFFFFFF:06X}.")


async def cmd_test(tira):
    for nombre, cuerpo in (
        ("encender", cuerpo_encendido(True)),
        ("rojo", cuerpo_color(corregir_tono(0), 100, 100)),
        ("verde", cuerpo_color(corregir_tono(120), 100, 100)),
        ("azul", cuerpo_color(corregir_tono(240), 100, 100)),
    ):
        print(f"  -> {nombre}")
        await tira.enviar(cuerpo)
        await asyncio.sleep(1.5)
    print("Prueba terminada.")


def _distancia_hsv(a, b):
    dh = abs(a[0] - b[0])
    return max(min(dh, 360 - dh) / 3.0, abs(a[1] - b[1]) / 4.0, abs(a[2] - b[2]) / 4.0)


async def cmd_pantalla(tira, ganancia, monitor):
    from .luz_pantalla import CapturadorPantalla, calcular_nivel_brillo

    print("Sincronizando la tira con la pantalla. Ctrl+C para detener.")
    await tira.enviar(cuerpo_encendido(True))
    captor = CapturadorPantalla(monitor)
    color_suave = brillo_suave = ultimo = None
    try:
        while True:
            try:
                color, luminancia = await captor.leer()
            except Exception as exc:
                print(f"  no pude leer la pantalla ({type(exc).__name__})")
                await asyncio.sleep(0.5)
                continue
            if color is not None:
                color_suave = color if color_suave is None else tuple(
                    s + 0.8 * (o - s) for s, o in zip(color_suave, color))
            elif color_suave is None:
                color_suave = (255, 255, 255)
            brillo_suave = luminancia if brillo_suave is None else brillo_suave + 0.8 * (luminancia - brillo_suave)
            h, s, _ = colorsys.rgb_to_hsv(*(c / 255 for c in color_suave))
            v = max(1, min(100, int(round(calcular_nivel_brillo(brillo_suave, ganancia) / 10))))
            nuevo = (int(round(h * 360)) % 361, int(round(s * 100)), v)
            if ultimo is None or _distancia_hsv(nuevo, ultimo) >= 1.0:
                await tira.enviar(cuerpo_color(corregir_tono(nuevo[0]), nuevo[1], nuevo[2]))
                ultimo = nuevo
            else:
                await asyncio.sleep(0.05)
    finally:
        captor.cerrar()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("comando", choices=["verificar", "emitir-prueba", "escuchar", "test",
                                        "encender", "apagar", "color", "pantalla", "paquete", "contador"])
    ap.add_argument("extra", nargs="*")
    ap.add_argument("--seq", type=lambda v: int(v, 0), default=None, help="contador a usar con 'paquete'")
    ap.add_argument("--sin-nombre", action="store_true", help="emite solo el UUID cifrado (Windows no deja poner nombre)")
    ap.add_argument("--brillo", type=int, default=100)
    ap.add_argument("--dwell", type=float, default=None, help="segundos que se mantiene cada anuncio")
    ap.add_argument("--puerto", default=None, help="placa ESP32: 'auto' o el puerto (COM5)")
    ap.add_argument("--ventana", type=int, default=VENTANA_ARRANQUE)
    ap.add_argument("--segundos", type=int, default=60)
    ap.add_argument("--monitor", type=int, default=1)
    ap.add_argument("--resincronizar", action="store_true", help="vuelve a hacer el barrido de contadores")
    a = ap.parse_args()

    if a.comando == "verificar":
        sys.exit(0 if cmd_verificar() else 1)
    if a.comando == "contador":
        if not a.extra:
            sys.exit("Uso: contador 0x07C840   (el ultimo contador que viste con 'escuchar')")
        return cmd_contador(a.extra[0])
    if a.comando == "paquete":
        return cmd_paquete(a.extra[0] if a.extra else "", a.seq)
    if a.comando == "emitir-prueba":
        return await cmd_emitir_prueba(crear_emisor(a))
    if a.comando == "escuchar":
        return await cmd_escuchar(a.segundos)

    emisor = crear_emisor(a)
    dwell = a.dwell if a.dwell is not None else (DWELL_SERIE if a.puerto else DWELL_COMANDO)
    tira = Tira(emisor, dwell=dwell, ventana=a.ventana)
    if a.resincronizar:
        tira.estado["sincronizado"] = False
    try:
        await _ejecutar(a, tira)
    finally:
        if hasattr(emisor, "cerrar"):
            emisor.cerrar()


async def _ejecutar(a, tira):
    if a.comando == "test":
        await cmd_test(tira)
    elif a.comando == "encender":
        await tira.encender(True)
    elif a.comando == "apagar":
        await tira.encender(False)
    elif a.comando == "color":
        try:
            rgb = tuple(int(v) for v in a.extra)
        except ValueError:
            rgb = ()
        if len(rgb) != 3:
            sys.exit("Uso: color R G B   (cada valor de 0 a 255)")
        await tira.color_rgb(rgb, max(1, min(100, a.brillo)) / 100)
    else:
        await cmd_pantalla(tira, max(1, min(1000, a.brillo)) / 100, a.monitor)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nDetenido.")
