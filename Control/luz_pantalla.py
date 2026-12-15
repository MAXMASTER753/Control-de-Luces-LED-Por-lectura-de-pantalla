"""
Control del bombillo Tuya BLE (TY, DC:23:4D:8A:95:E6) desde el PC.

Uso:
    iniciar_luz_java.bat                   # abre la interfaz Java
    python -m Control.luz_pantalla diag       # se conecta y muestra los datapoints del bombillo
    python -m Control.luz_pantalla test       # prueba rojo, verde, azul y vuelve a blanco
    python -m Control.luz_pantalla pantalla   # sincroniza con el color dominante de la pantalla
    python -m Control.luz_pantalla interfaz  # abre la interfaz grafica

Opciones utiles:
    --debug            muestra el detalle de la conexion
    --brillo 80        brillo maximo en % (solo modo pantalla)
    --monitor 1        monitor a capturar (1 = principal)

En la interfaz Java, la ganancia puede amplificarse hasta 1000%. Conecta el bombillo
antes de iniciar la lectura o aplicar colores. El blanco puro y los grises usan el
modo blanco dedicado del dispositivo.

Necesita el archivo "Devide 1/devices.json" (el que genera "python -m tinytuya wizard").
La local_key se lee de ahi y no se envia a ningun lado.
"""
import argparse
import asyncio
import colorsys
import concurrent.futures
import json
import logging
import logging.handlers
import queue
import subprocess
import threading
import sys
import time
from pathlib import Path
from struct import pack

from bleak import BleakScanner
from bleak.exc import BleakError

from .const import TuyaBLECode
from .tuya_ble import (
    AbstaractTuyaBLEDeviceManager,
    TuyaBLEDataPointType,
    TuyaBLEDevice,
    TuyaBLEDeviceCredentials,
)

MAC = "DC:23:4D:8A:95:E6"
DEVICES_JSON = Path(__file__).with_name("Devide 1") / "devices.json"
GANANCIA_BASE_PANTALLA = 5.0

# Datapoints estandar de las luces Tuya con codigos "v2".
# El comando "diag" muestra los reales; si difieren, cambialos aqui.
DP_SWITCH = 1    # switch_led        (bool)
DP_MODE = 2      # work_mode         (enum: 0 white, 1 colour, 2 scene, 3 music)
DP_BRIGHT = 3    # bright_value_v2   (10..1000)
DP_TEMP = 4      # temp_value_v2     (0..1000)
DP_COLOUR = 5    # colour_data_v2    (texto "HHHHSSSSVVVV" en hex)

T = TuyaBLEDataPointType


class Manager(AbstaractTuyaBLEDeviceManager):
    def __init__(self, creds):
        self._creds = creds

    async def get_device_credentials(self, address, force_update=False, save_data=False):
        return self._creds


def cargar_credenciales():
    if not DEVICES_JSON.exists():
        sys.exit(f"No encuentro {DEVICES_JSON}. Copia aqui el devices.json de tinytuya.")
    datos = json.loads(DEVICES_JSON.read_text(encoding="utf-8"))
    for d in datos:
        if str(d.get("mac", "")).upper() == MAC:
            return TuyaBLEDeviceCredentials(
                uuid=d["uuid"],
                local_key=d["key"],
                device_id=d["id"],
                category=d.get("category", "dj"),
                product_id=d.get("product_id", ""),
                device_name=d.get("name"),
                product_model=None,
                product_name=d.get("product_name"),
            )
    sys.exit(f"En devices.json no hay ningun dispositivo con la MAC {MAC}.")


# ---------------------------------------------------------------------------
# Ajustes de estabilidad (puedes tocarlos si hace falta)
# ---------------------------------------------------------------------------
INTERVALO_MIN_ENVIO = 0.18   # s minimos entre dos paquetes de color (~5 por segundo)
REFRESCO_COMPLETO = 12.0     # s: cada tanto se reenvia el estado completo por si la luz lo perdio
KEEPALIVE = 15.0             # s sin enviar nada -> se manda una consulta para comprobar el enlace
TIMEOUT_ENVIO = 6.0          # s maximos para escribir un paquete antes de dar la conexion por caida
TIMEOUT_CONEXION = 45.0      # s maximos para conectar y emparejar
BUSQUEDA_BT = 8.0            # s maximos buscando el bombillo en cada intento
PROBE_INTERVALO = 12.0       # s entre comprobaciones con confirmacion de que el bombillo responde
PROBE_TIMEOUT = 5.0          # s maximos esperando esa confirmacion
CAPTURA_TIMEOUT = 3.0        # s maximos para leer un cuadro de la pantalla
RECREAR_CAPTURA_CADA = 30.0  # s: se reinicia el capturador de pantalla de forma preventiva

LOG = logging.getLogger("luz")


def _configurar_log():
    """Guarda un registro en Control/diagnostico_luz.log para investigar fallos."""
    if getattr(_configurar_log, "hecho", False):
        return
    _configurar_log.hecho = True
    try:
        archivo = logging.handlers.RotatingFileHandler(
            Path(__file__).with_name("diagnostico_luz.log"),
            maxBytes=300_000, backupCount=1, encoding="utf-8",
        )
    except OSError:
        return
    archivo.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
    logging.getLogger().addHandler(archivo)
    LOG.setLevel(logging.INFO)



class ConexionPerdida(Exception):
    """No hay conexion utilizable con el bombillo."""


def _codificar_dp(dp_id, tipo, valor):
    """Mismo formato que usa la libreria: id, tipo, longitud, valor."""
    match tipo:
        case T.DT_BOOL:
            crudo = pack(">B", 1 if valor else 0)
        case T.DT_VALUE:
            crudo = pack(">i", int(valor))
        case T.DT_ENUM:
            crudo = pack(">B", int(valor))
        case T.DT_STRING:
            crudo = str(valor).encode()
        case _:
            crudo = bytes(valor)
    return pack(">BBB", dp_id, tipo.value, len(crudo)) + crudo


async def _buscar_bombillo(timeout):
    """Escanea y se detiene en cuanto ve el bombillo (no espera el tiempo completo)."""
    visto = asyncio.Event()
    hallazgo = {}

    def al_detectar(dispositivo, datos):
        if dispositivo.address.upper() == MAC and not visto.is_set():
            hallazgo["dev"], hallazgo["adv"] = dispositivo, datos
            visto.set()

    async with BleakScanner(detection_callback=al_detectar):
        try:
            await asyncio.wait_for(visto.wait(), timeout)
        except asyncio.TimeoutError:
            pass
    return hallazgo.get("dev"), hallazgo.get("adv")


class Bombillo:
    """Conexion al bombillo que se recupera sola.

    - No depende de la reconexion interna de la libreria (que se enreda): si el enlace
      cae, descarta el objeto y crea uno nuevo.
    - Envia los paquetes sin esperar confirmacion (la libreria esperaba hasta 60 s
      por cada uno y dejaba todo congelado si se perdia una).
    - Solo transmite los datapoints que cambiaron, lo que reduce mucho el trafico.
    """

    def __init__(self, notificar=None):
        self._notificar = notificar or print
        self._creds = cargar_credenciales()
        self._luz = None
        self._conectado = False
        self._publicado = None
        self._cerrado = False
        self._cache = {}
        self._ultimo_envio = 0.0
        self._conectado_desde = 0.0
        self._caidas_seguidas = 0
        self._enviados = 0
        self._ultimo_ack = 0.0
        self._proximo_probe = 0.0
        self._fallos_probe = 0
        _configurar_log()
        self._candado = asyncio.Lock()
        self.al_cambiar_conexion = None   # callback(bool), opcional

    # ----- estado -----
    @property
    def dispositivo(self):
        return self._luz

    @property
    def conectado(self):
        luz = self._luz
        return bool(
            self._conectado
            and luz is not None
            and luz._client is not None
            and luz._client.is_connected
            and luz._is_paired
        )

    def _avisar(self, mensaje):
        try:
            self._notificar(mensaje)
        except Exception:
            pass

    def _publicar(self, valor):
        if valor == self._publicado:
            return
        self._publicado = valor
        if self.al_cambiar_conexion is not None:
            try:
                self.al_cambiar_conexion(valor)
            except Exception:
                pass

    def resumen(self):
        ahora = time.monotonic()
        return (
            f"conectado={self.conectado} paquetes={self._enviados} "
            f"ultimo_envio_hace={ahora - self._ultimo_envio:.0f}s "
            f"ultimo_ack_hace={ahora - self._ultimo_ack:.0f}s "
            f"caidas_seguidas={self._caidas_seguidas}"
        )

    def _marcar_caido(self):
        if self._conectado:
            LOG.warning("Conexion marcada como caida (%s)", self.resumen())
        if self._conectado:
            # Si la sesion duro poco, se sube la espera antes de reconectar para no
            # entrar en un ciclo rapido de conectar/desconectar.
            if time.monotonic() - self._conectado_desde < 30:
                self._caidas_seguidas += 1
            else:
                self._caidas_seguidas = 0
        self._conectado = False
        self._publicar(False)

    # ----- conexion -----
    def _callback_desconexion(self, luz):
        def al_desconectar():
            if luz is not self._luz:
                return
            # Evita que la libreria intente reconectar por su cuenta: lo hacemos nosotros.
            luz._expected_disconnect = True
            self._marcar_caido()

        return al_desconectar

    async def _cerrar_luz(self):
        luz, self._luz = self._luz, None
        self._conectado = False
        self._cache.clear()
        if luz is None:
            return
        luz._expected_disconnect = True
        try:
            await asyncio.wait_for(luz.stop(), 10)
        except Exception:
            pass

    async def _conectar_una_vez(self):
        self._avisar("Buscando el bombillo por Bluetooth...")
        try:
            ble_dev, adv = await _buscar_bombillo(BUSQUEDA_BT)
        except (BleakError, OSError) as exc:
            raise ConexionPerdida(
                f"Bluetooth no disponible ({type(exc).__name__}). Revisa que este encendido."
            ) from exc
        if ble_dev is None:
            raise ConexionPerdida(
                "No veo el bombillo. Revisa que este encendido, cerca del PC, "
                "y que la app Tuya y el Bluetooth del celular esten cerrados/apagados."
            )
        senal = f" (senal {adv.rssi} dBm)" if adv is not None else ""
        self._avisar(f"Encontrado{senal}. Conectando y emparejando...")
        luz = TuyaBLEDevice(Manager(self._creds), ble_dev, adv)
        luz.register_disconnected_callback(self._callback_desconexion(luz))
        self._luz = luz
        self._cache.clear()
        try:
            await luz.initialize()
            await asyncio.wait_for(luz.update(), TIMEOUT_CONEXION)
            if not (luz._client and luz._client.is_connected and luz._is_paired):
                raise ConexionPerdida("No se pudo emparejar con el bombillo.")
        except asyncio.CancelledError:
            await self._cerrar_luz()
            raise
        except ConexionPerdida:
            await self._cerrar_luz()
            raise
        except asyncio.TimeoutError as exc:
            await self._cerrar_luz()
            raise ConexionPerdida("El bombillo no respondio a tiempo.") from exc
        except Exception as exc:
            await self._cerrar_luz()
            raise ConexionPerdida(f"{type(exc).__name__}: {exc}") from exc
        self._conectado = True
        self._conectado_desde = self._ultimo_envio = self._ultimo_ack = time.monotonic()
        self._proximo_probe = self._conectado_desde + PROBE_INTERVALO
        self._fallos_probe = 0
        LOG.info("Conectado y emparejado con el bombillo")
        self._publicar(True)
        self._avisar("Conectado.")

    async def conectar(self, intentos=3):
        async with self._candado:
            if self.conectado:
                return
            await self._cerrar_luz()
            ultimo = None
            for _ in range(max(1, intentos)):
                if self._cerrado:
                    raise ConexionPerdida("Conexion cerrada.")
                try:
                    await self._conectar_una_vez()
                    return
                except ConexionPerdida as exc:
                    ultimo = exc
                    await asyncio.sleep(1)
            raise ultimo

    async def _dormir(self, segundos, debe_detener):
        fin = time.monotonic() + segundos
        while time.monotonic() < fin and not debe_detener():
            await asyncio.sleep(0.2)

    async def asegurar(self, debe_detener=lambda: False):
        """Reconecta con espera creciente hasta lograrlo o hasta que pidan detener."""
        espera = 1.0
        previa = min(1.5 * self._caidas_seguidas, 12.0)
        if previa > 0 and not self.conectado:
            self._avisar(f"Esperando {previa:.0f} s antes de reconectar...")
            await self._dormir(previa, debe_detener)
        while not self.conectado:
            if debe_detener() or self._cerrado:
                raise ConexionPerdida("Cancelado.")
            try:
                await self.conectar(intentos=1)
            except ConexionPerdida as exc:
                self._avisar(f"{exc} Reintentando en {espera:.0f} s...")
                await self._dormir(espera, debe_detener)
                espera = min(espera * 2, 10.0)

    # ----- envio -----
    async def enviar(self, cambios, forzar=False):
        """cambios: lista de (dp_id, tipo, valor). Devuelve True si mando algo."""
        if not self.conectado:
            raise ConexionPerdida("Sin conexion con el bombillo.")
        pendientes = [
            c for c in cambios if forzar or self._cache.get(c[0]) != c[2]
        ]
        if not pendientes:
            return False
        datos = b"".join(_codificar_dp(*c) for c in pendientes)
        try:
            await asyncio.wait_for(
                self._luz._send_packet(TuyaBLECode.FUN_SENDER_DPS, datos, False),
                TIMEOUT_ENVIO,
            )
        except Exception as exc:
            LOG.warning("Fallo al enviar: %s: %s", type(exc).__name__, exc)
            self._marcar_caido()
            raise ConexionPerdida(f"{type(exc).__name__}: {exc}") from exc
        for dp_id, _, valor in pendientes:
            self._cache[dp_id] = valor
        self._ultimo_envio = time.monotonic()
        self._enviados += 1
        return True

    async def mantener_vivo(self):
        """Cada PROBE_INTERVALO s comprueba, con confirmacion, que el bombillo contesta.

        Detecta enlaces "zombi": Windows cree que sigue conectado pero el bombillo ya no
        hace caso. Dos fallos seguidos provocan una reconexion limpia."""
        if not self.conectado or time.monotonic() < self._proximo_probe:
            return
        try:
            await asyncio.wait_for(
                self._luz._send_packet(TuyaBLECode.FUN_SENDER_DEVICE_STATUS, b"", True),
                PROBE_TIMEOUT,
            )
        except Exception as exc:
            self._fallos_probe += 1
            LOG.warning("Sin respuesta del bombillo (%d/2): %s", self._fallos_probe, type(exc).__name__)
            if self._fallos_probe >= 2:
                self._marcar_caido()
                raise ConexionPerdida("El bombillo dejo de responder.") from exc
            self._proximo_probe = time.monotonic() + 2.0
            return
        self._fallos_probe = 0
        self._ultimo_ack = time.monotonic()
        self._proximo_probe = self._ultimo_ack + PROBE_INTERVALO

    async def stop(self):
        self._cerrado = True
        await self._cerrar_luz()
        self._publicar(False)


async def conectar(notificar=None):
    luz = Bombillo(notificar)
    try:
        await luz.conectar()
    except BaseException:
        await luz.stop()
        raise
    return luz


async def poner(luz, cambios, forzar=True):
    """Envio manual (pruebas y color fijo): reconecta si hace falta y manda todo."""
    await luz.asegurar()
    await luz.enviar(cambios, forzar=forzar)


def cadena_color(r, g, b, brillo=1.0):
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    h = int(round(h * 360)) % 361
    s = int(round(s * 1000))
    v = int(round(max(0.01, v * brillo) * 1000))
    v = max(10, min(1000, v))
    return f"{h:04x}{s:04x}{v:04x}"


def es_blanco_o_gris(rgb):
    return rgb[0] == rgb[1] == rgb[2]


async def aplicar_rgb(luz, rgb, brillo=1.0):
    if es_blanco_o_gris(rgb):
        nivel = max(10, min(1000, int(round(rgb[0] / 255 * brillo * 1000))))
        await poner(
            luz,
            [
                (DP_SWITCH, T.DT_BOOL, True),
                (DP_MODE, T.DT_ENUM, 0),
                (DP_BRIGHT, T.DT_VALUE, nivel),
                (DP_TEMP, T.DT_VALUE, 1000),
            ],
        )
        return

    await poner(
        luz,
        [
            (DP_SWITCH, T.DT_BOOL, True),
            (DP_MODE, T.DT_ENUM, 1),
            (DP_BRIGHT, T.DT_VALUE, 1000),
            (DP_COLOUR, T.DT_STRING, cadena_color(*rgb, brillo)),
        ],
    )


def cadena_hsv(hue, saturacion, valor, brillo=1.0):
    h = int(round(hue)) % 360
    s = max(0, min(1000, int(round(saturacion * 1000))))
    v = max(10, min(1000, int(round(max(0.01, valor * brillo) * 1000))))
    return f"{h:04x}{s:04x}{v:04x}"


async def cmd_diag(luz):
    await asyncio.sleep(3)
    dispositivo = luz.dispositivo
    dps = dispositivo.datapoints._datapoints
    print(f"\nProtocolo: {dispositivo.protocol_version}  Firmware: {dispositivo.device_version}")
    print(f"Datapoints recibidos: {len(dps)}")
    for dp_id, dp in sorted(dps.items()):
        print(f"  DP {dp_id:>3}  tipo={dp.type.name:<10} valor={dp.value!r}")
    print("\nCopia este bloque y pegalo en el chat.")


async def cmd_test(luz):
    print("Encendiendo y poniendo modo color...")
    await poner(
        luz,
        [
            (DP_SWITCH, T.DT_BOOL, True),
            (DP_MODE, T.DT_ENUM, 1),
            (DP_BRIGHT, T.DT_VALUE, 1000),
        ],
    )
    for nombre, rgb in (("rojo", (255, 0, 0)), ("verde", (0, 255, 0)), ("azul", (0, 0, 255))):
        print(f"  -> {nombre}")
        await poner(luz, [(DP_COLOUR, T.DT_STRING, cadena_color(*rgb))])
        await asyncio.sleep(2)
    print("Volviendo a luz blanca.")
    await poner(
        luz,
        [
            (DP_MODE, T.DT_ENUM, 0),
            (DP_BRIGHT, T.DT_VALUE, 1000),
            (DP_TEMP, T.DT_VALUE, 1000),
        ],
    )


def analizar_pixeles(px):
    import numpy as np

    px = np.asarray(px).reshape(-1, 3).astype(int)
    brillo = float(
        np.mean(0.2126 * px[:, 0] + 0.7152 * px[:, 1] + 0.0722 * px[:, 2])
        / 255
    )
    sat = px.max(axis=1) - px.min(axis=1)
    util = px[(px.max(axis=1) > 40) & (sat > 30)]
    if len(util) < 20:          # pantalla muy oscura o gris: usa el promedio
        return None, brillo
    cuantizados = (util // 32) * 32 + 16
    colores, cuentas = np.unique(cuantizados, axis=0, return_counts=True)
    color = tuple(int(v) for v in colores[cuentas.argmax()])
    return color, brillo


def color_pantalla(sct, monitor):
    import numpy as np
    from PIL import Image

    shot = sct.grab(sct.monitors[monitor])
    im = Image.frombytes("RGB", shot.size, shot.rgb).resize((64, 36))
    return analizar_pixeles(np.array(im))


def listar_monitores():
    import mss

    capturador = mss.mss()
    try:
        return [
            (indice, pantalla["width"], pantalla["height"])
            for indice, pantalla in enumerate(capturador.monitors[1:], start=1)
        ]
    finally:
        capturador.close()


def capturar_previsualizacion(monitor):
    from io import BytesIO

    import mss
    from PIL import Image

    capturador = mss.mss()
    try:
        if monitor < 0 or monitor >= len(capturador.monitors):
            raise ValueError("La pantalla seleccionada no está disponible.")
        pantalla = capturador.monitors[monitor]
        captura = capturador.grab(pantalla)
        imagen = Image.frombytes("RGB", captura.size, captura.rgb)
        imagen.thumbnail((480, 270))
        salida = BytesIO()
        imagen.save(salida, format="JPEG", quality=70)
        return salida.getvalue()
    finally:
        capturador.close()


def calcular_nivel_brillo(luminancia, ganancia):
    nivel = luminancia * ganancia / GANANCIA_BASE_PANTALLA * 1000
    return max(10, min(1000, int(round(nivel))))


def _resolver(futuro, resultado, error):
    if futuro.done():
        return
    if error is not None:
        futuro.set_exception(error)
    else:
        futuro.set_result(resultado)


class _TrabajadorCaptura:
    """Hilo propio (mss debe usarse siempre desde el mismo hilo). Es daemon: si una
    captura se queda colgada no impide cerrar el programa."""

    def __init__(self, monitor):
        self.monitor = monitor
        self.cola = queue.Queue()
        self.sct = None
        self.desde = 0.0
        self.negros = 0
        threading.Thread(target=self._bucle, name="captura", daemon=True).start()

    def _cerrar_sct(self):
        if self.sct is not None:
            try:
                self.sct.close()
            except Exception:
                pass
            self.sct = None

    def _capturar(self):
        import mss

        ahora = time.monotonic()
        if self.sct is not None and ahora - self.desde > RECREAR_CAPTURA_CADA:
            self._cerrar_sct()
        if self.sct is None:
            self.sct = mss.mss()
            self.desde = ahora
            self.negros = 0
        try:
            color, brillo = color_pantalla(self.sct, self.monitor)
        except Exception:
            self._cerrar_sct()
            raise
        if brillo <= 0.0:
            self.negros += 1
            if self.negros >= 3:     # varios cuadros totalmente negros: reinicia la captura
                LOG.info("Cuadros negros repetidos; reinicio el capturador")
                self._cerrar_sct()
        else:
            self.negros = 0
        return color, brillo

    def _bucle(self):
        while True:
            tarea = self.cola.get()
            if tarea is None:
                self._cerrar_sct()
                return
            loop, futuro = tarea
            try:
                resultado, error = self._capturar(), None
            except BaseException as exc:
                resultado, error = None, exc
            try:
                loop.call_soon_threadsafe(_resolver, futuro, resultado, error)
            except RuntimeError:
                return


class CapturadorPantalla:
    def __init__(self, monitor):
        self._monitor = monitor
        self._trabajador = _TrabajadorCaptura(monitor)

    async def leer(self):
        loop = asyncio.get_running_loop()
        futuro = loop.create_future()
        self._trabajador.cola.put((loop, futuro))
        try:
            return await asyncio.wait_for(futuro, CAPTURA_TIMEOUT)
        except asyncio.TimeoutError:
            LOG.warning("La captura no respondio en %.0f s; creo un capturador nuevo.", CAPTURA_TIMEOUT)
            self._trabajador.cola.put(None)
            self._trabajador = _TrabajadorCaptura(self._monitor)
            raise

    def cerrar(self):
        self._trabajador.cola.put(None)


def cambios_pantalla(rgb, nivel_brillo):
    """DPs que representan este color. Si es gris/blanco usa el modo blanco."""
    nivel = max(10, min(1000, int(round(nivel_brillo / 10)) * 10))
    if es_blanco_o_gris(rgb):
        return [
            (DP_SWITCH, T.DT_BOOL, True),
            (DP_MODE, T.DT_ENUM, 0),
            (DP_BRIGHT, T.DT_VALUE, nivel),
            (DP_TEMP, T.DT_VALUE, 1000),
        ]
    h, s, _ = colorsys.rgb_to_hsv(*(canal / 255 for canal in rgb))
    return [
        (DP_SWITCH, T.DT_BOOL, True),
        (DP_MODE, T.DT_ENUM, 1),
        (DP_BRIGHT, T.DT_VALUE, nivel),
        (DP_COLOUR, T.DT_STRING, cadena_hsv(h * 360, s, 1.0)),
    ]


async def cmd_pantalla(luz, brillo, monitor):
    print("Sincronizando con la pantalla. Ctrl+C para detener.")
    await sincronizar_pantalla(luz, brillo, monitor, lambda: False, None, print)


async def sincronizar_pantalla(
    luz, brillo, monitor, debe_detener, color_actualizado=None, estado=None, observador=None
):
    informar = estado or (lambda mensaje: None)
    captor = CapturadorPantalla(monitor)
    color_suave = None
    brillo_suave = None
    ultimo = None            # ultimo estado (r, g, b, brillo) enviado
    ultimo_envio = 0.0
    ultimo_completo = 0.0
    fallos_captura = 0
    capturas = 0
    ultimo_latido = 0.0
    LOG.info("Lectura de pantalla iniciada (monitor %s)", monitor)
    try:
        while not debe_detener():
            # 1) Conexion: si se cayo, se recupera sin cerrar la lectura.
            if not luz.conectado:
                informar("Conexion perdida. Reconectando con el bombillo...")
                try:
                    await luz.asegurar(debe_detener)
                except ConexionPerdida:
                    break
                ultimo = None
                informar("Conectado. Leyendo la pantalla...")

            # 2) Captura (si falla, se reintenta sin terminar el bucle).
            try:
                color_objetivo, brillo_objetivo = await captor.leer()
                fallos_captura = 0
                capturas += 1
            except Exception as exc:
                fallos_captura += 1
                LOG.warning("Fallo de captura #%d: %s", fallos_captura, type(exc).__name__)
                if fallos_captura == 1 or fallos_captura % 40 == 0:
                    informar(f"No pude leer la pantalla ({type(exc).__name__}). Reintentando...")
                await asyncio.sleep(0.5)
                continue

            if color_objetivo is not None:
                color_suave = color_objetivo if color_suave is None else tuple(
                    s + 0.8 * (o - s) for s, o in zip(color_suave, color_objetivo)
                )
            elif color_suave is None:
                color_suave = (255, 255, 255)
            brillo_suave = (
                brillo_objetivo
                if brillo_suave is None
                else brillo_suave + 0.8 * (brillo_objetivo - brillo_suave)
            )
            rgb = tuple(int(round(c)) for c in color_suave)
            nivel_brillo = calcular_nivel_brillo(brillo_suave, brillo)
            if color_actualizado is not None:
                color_actualizado(rgb)
            if observador is not None:
                observador(rgb, nivel_brillo)     # otros dispositivos (la tira) reciben el mismo color

            # 3) Envio (solo lo que cambio, con ritmo limitado).
            nuevo = (*rgb, nivel_brillo)
            ahora = time.monotonic()
            transcurrido = ahora - ultimo_envio
            distancia = 999 if ultimo is None else sum(abs(a - b) for a, b in zip(nuevo, ultimo))
            refresco = ahora - ultimo_completo >= REFRESCO_COMPLETO
            toca_enviar = ultimo is None or refresco or (
                nuevo != ultimo
                and transcurrido >= INTERVALO_MIN_ENVIO
                and (distancia > 8 or transcurrido >= 0.3)
            )
            try:
                if toca_enviar:
                    await luz.enviar(cambios_pantalla(rgb, nivel_brillo), forzar=refresco or ultimo is None)
                    ultimo, ultimo_envio = nuevo, ahora
                    if refresco or ultimo_completo == 0.0:
                        ultimo_completo = ahora
                await luz.mantener_vivo()
            except ConexionPerdida as exc:
                informar(f"Se perdio la conexion ({exc}).")
                continue
            if ahora - ultimo_latido >= 10:
                ultimo_latido = ahora
                LOG.info(
                    "latido: capturas=%d color=#%02X%02X%02X brillo=%d | %s",
                    capturas, *rgb, nivel_brillo, luz.resumen(),
                )
            await asyncio.sleep(0.05)
    finally:
        LOG.info("Lectura de pantalla detenida")
        captor.cerrar()


def cmd_interfaz():
    import queue
    import threading
    import tkinter as tk
    from tkinter import ttk
    import numpy as np
    from PIL import Image, ImageDraw, ImageTk

    eventos = queue.Queue()
    root = tk.Tk()
    root.title("Luz ambiental")
    root.resizable(True, True)
    root.geometry("900x700")
    root.minsize(640, 640)
    root.configure(bg="#17191e")

    fondo = "#17191e"
    tarjeta = "#24272e"
    texto = "#f4f4f5"
    tenue = "#a1a1aa"
    acento = "#45d6a0"
    estado = tk.StringVar(value="Conecta el bombillo para empezar.")
    color_texto = tk.StringVar(value="COLOR SELECCIONADO")
    intensidad = tk.IntVar(value=200)

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=fondo, foreground=texto, font=("Segoe UI", 9))
    style.configure("TFrame", background=fondo)
    style.configure("Card.TFrame", background=tarjeta)
    style.configure("Title.TLabel", background=fondo, foreground=texto, font=("Segoe UI", 19, "bold"))
    style.configure("Subtitle.TLabel", background=fondo, foreground=tenue, font=("Segoe UI", 9))
    style.configure("CardTitle.TLabel", background=tarjeta, foreground=texto, font=("Segoe UI", 11, "bold"))
    style.configure("CardText.TLabel", background=tarjeta, foreground=tenue)
    style.configure(
        "Primary.TButton",
        background=acento,
        foreground="#102019",
        borderwidth=0,
        padding=(12, 8),
        font=("Segoe UI", 9, "bold"),
    )
    style.map(
        "Primary.TButton",
        background=[("disabled", "#52655e"), ("active", "#6ce9b8")],
        foreground=[("disabled", "#d0d5d3")],
    )
    style.configure(
        "Secondary.TButton",
        background="#3a3e47",
        foreground=texto,
        borderwidth=0,
        padding=(12, 8),
    )
    style.map("Secondary.TButton", background=[("disabled", "#30333a"), ("active", "#4b505b")])

    class SelectorColor(tk.Canvas):
        def __init__(self, parent, cambiado):
            self.size = 280
            super().__init__(
                parent,
                width=self.size,
                height=self.size,
                bg=tarjeta,
                highlightthickness=0,
                bd=0,
            )
            self._actualizar_geometria()
            self.cambiado = cambiado
            self.hue = 220.0
            self.saturacion = 0.8
            self.valor = 0.9
            self.activo = True
            self._redimension_job = None
            self.imagen_rueda = ImageTk.PhotoImage(self._crear_rueda())
            self.elemento_rueda = self.create_image(
                self._offset_x,
                self._offset_y,
                image=self.imagen_rueda,
                anchor="nw",
            )
            self.elemento_triangulo = self.create_image(
                self._offset_x,
                self._offset_y,
                anchor="nw",
            )
            self.bind("<Button-1>", self._seleccionar)
            self.bind("<B1-Motion>", self._seleccionar)
            self.bind("<Configure>", self._programar_redimension)
            self._dibujar_triangulo()
            self._dibujar_indicadores()

        def _actualizar_geometria(self):
            self.centro = self.size / 2
            self.radio_exterior = self.size * 0.486
            self.radio_interior = self.size * 0.389
            self.punto_a = (self.centro, self.centro - self.size * 0.318)
            self.punto_b = (self.centro - self.size * 0.275, self.centro + self.size * 0.161)
            self.punto_c = (self.centro + self.size * 0.275, self.centro + self.size * 0.161)
            self._offset_x = max(0, (self.winfo_width() - self.size) / 2)
            self._offset_y = max(0, (self.winfo_height() - self.size) / 2)

        def _programar_redimension(self, _evento):
            if self._redimension_job is not None:
                self.after_cancel(self._redimension_job)
            self._redimension_job = self.after(100, self._redimensionar)

        def _redimensionar(self):
            self._redimension_job = None
            nuevo_tamano = int(min(self.winfo_width(), self.winfo_height(), 460))
            if nuevo_tamano < 180 or abs(nuevo_tamano - self.size) < 6:
                return
            self.size = nuevo_tamano
            self._actualizar_geometria()
            self.imagen_rueda = ImageTk.PhotoImage(self._crear_rueda())
            self.coords(self.elemento_rueda, self._offset_x, self._offset_y)
            self.itemconfigure(self.elemento_rueda, image=self.imagen_rueda)
            self.coords(self.elemento_triangulo, self._offset_x, self._offset_y)
            self._dibujar_triangulo()
            self._dibujar_indicadores()

        def _crear_rueda(self):
            yy, xx = np.mgrid[0:self.size, 0:self.size]
            dx = xx - self.centro
            dy = yy - self.centro
            radio = np.sqrt(dx * dx + dy * dy)
            mascara = (radio >= self.radio_interior) & (radio <= self.radio_exterior)
            hue = (np.degrees(np.arctan2(dy, dx)) % 360) / 60
            sector = np.floor(hue).astype(int) % 6
            fraccion = hue - np.floor(hue)
            uno = np.ones_like(fraccion)
            cero = np.zeros_like(fraccion)
            rojo = np.choose(sector, (uno, 1 - fraccion, cero, cero, fraccion, uno))
            verde = np.choose(sector, (fraccion, uno, uno, 1 - fraccion, cero, cero))
            azul = np.choose(sector, (cero, cero, fraccion, uno, uno, 1 - fraccion))
            pixels = np.zeros((self.size, self.size, 4), dtype=np.uint8)
            pixels[mascara, 0] = (rojo[mascara] * 255).astype(np.uint8)
            pixels[mascara, 1] = (verde[mascara] * 255).astype(np.uint8)
            pixels[mascara, 2] = (azul[mascara] * 255).astype(np.uint8)
            pixels[mascara, 3] = 255
            return Image.fromarray(pixels, "RGBA")

        def _crear_triangulo(self):
            yy, xx = np.mgrid[0:self.size, 0:self.size]
            ax, ay = self.punto_a
            bx, by = self.punto_b
            cx, cy = self.punto_c
            denominador = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            wa = ((by - cy) * (xx - cx) + (cx - bx) * (yy - cy)) / denominador
            wb = ((cy - ay) * (xx - cx) + (ax - cx) * (yy - cy)) / denominador
            wc = 1 - wa - wb
            dentro = (wa >= 0) & (wb >= 0) & (wc >= 0)
            matiz = np.array(colorsys.hsv_to_rgb(self.hue / 360, 1, 1))
            rgb = wa[..., None] * matiz + wb[..., None]
            pixels = np.zeros((self.size, self.size, 4), dtype=np.uint8)
            pixels[dentro, :3] = np.clip(rgb[dentro] * 255, 0, 255).astype(np.uint8)
            pixels[dentro, 3] = 255
            imagen = Image.fromarray(pixels, "RGBA")
            ImageDraw.Draw(imagen).polygon(
                (self.punto_a, self.punto_b, self.punto_c),
                outline=(255, 255, 255, 160),
                width=1,
            )
            return imagen

        def _dibujar_triangulo(self):
            self.imagen_triangulo = ImageTk.PhotoImage(self._crear_triangulo())
            self.itemconfigure(self.elemento_triangulo, image=self.imagen_triangulo)

        def _dibujar_indicadores(self):
            self.delete("indicador")
            angulo = np.radians(self.hue)
            radio = (self.radio_exterior + self.radio_interior) / 2
            x = self._offset_x + self.centro + np.cos(angulo) * radio
            y = self._offset_y + self.centro + np.sin(angulo) * radio
            self.create_oval(
                x - 8, y - 8, x + 8, y + 8,
                fill="#ffffff", outline="#17191e", width=2, tags="indicador",
            )
            wa = self.saturacion * self.valor
            wb = (1 - self.saturacion) * self.valor
            wc = 1 - self.valor
            x = self._offset_x + wa * self.punto_a[0] + wb * self.punto_b[0] + wc * self.punto_c[0]
            y = self._offset_y + wa * self.punto_a[1] + wb * self.punto_b[1] + wc * self.punto_c[1]
            rgb = self.get_rgb()
            hex_color = "#{:02x}{:02x}{:02x}".format(*rgb)
            self.create_oval(
                x - 8, y - 8, x + 8, y + 8,
                fill="#ffffff", outline="#17191e", width=2, tags="indicador",
            )
            self.create_oval(
                x - 4, y - 4, x + 4, y + 4,
                fill=hex_color, outline=hex_color, tags="indicador",
            )

        def get_color(self):
            return self.hue, self.saturacion, self.valor

        def get_rgb(self):
            return tuple(
                int(round(componente * 255))
                for componente in colorsys.hsv_to_rgb(
                    self.hue / 360,
                    self.saturacion,
                    self.valor,
                )
            )

        def set_enabled(self, enabled):
            self.activo = enabled
            self.configure(cursor="crosshair" if enabled else "arrow")

        def _seleccionar(self, evento):
            if not self.activo:
                return
            x = evento.x - self._offset_x
            y = evento.y - self._offset_y
            dx = x - self.centro
            dy = y - self.centro
            radio = np.sqrt(dx * dx + dy * dy)
            if self.radio_interior - 5 <= radio <= self.radio_exterior + 5:
                self.hue = float(np.degrees(np.arctan2(dy, dx)) % 360)
                self._dibujar_triangulo()
            else:
                ax, ay = self.punto_a
                bx, by = self.punto_b
                cx, cy = self.punto_c
                denominador = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
                wa = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / denominador
                wb = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / denominador
                wc = 1 - wa - wb
                if min(wa, wb, wc) < -0.02:
                    return
                pesos = np.maximum((wa, wb, wc), 0)
                wa, wb, wc = pesos / sum(pesos)
                self.valor = float(wa + wb)
                self.saturacion = float(wa / self.valor) if self.valor > 0 else 0
            self._dibujar_indicadores()
            self.cambiado()

    cuerpo = ttk.Frame(root, padding=18)
    cuerpo.pack(fill="both", expand=True)
    ttk.Label(cuerpo, text="Luz ambiental", style="Title.TLabel").pack(anchor="w")
    ttk.Label(
        cuerpo,
        text="Sincroniza el bombillo o elige un color a tu gusto.",
        style="Subtitle.TLabel",
    ).pack(anchor="w", pady=(2, 14))

    contenido = ttk.Frame(cuerpo)
    contenido.pack(fill="both", expand=True)
    contenido.columnconfigure(0, weight=1)
    contenido.columnconfigure(1, weight=1)
    contenido.rowconfigure(0, weight=1)
    panel_izquierdo = ttk.Frame(contenido)
    panel_derecho = ttk.Frame(contenido)
    panel_izquierdo.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
    panel_derecho.grid(row=0, column=1, sticky="nsew", padx=(8, 0))

    tarjeta_estado = ttk.Frame(panel_izquierdo, style="Card.TFrame", padding=12)
    tarjeta_estado.pack(fill="x", pady=(0, 10))
    ttk.Label(
        tarjeta_estado,
        textvariable=estado,
        style="CardTitle.TLabel",
        wraplength=420,
    ).pack(anchor="w")
    muestra_color = tk.Label(
        tarjeta_estado,
        textvariable=color_texto,
        bg="#4355a5",
        fg="#ffffff",
        height=2,
        font=("Segoe UI", 9, "bold"),
        anchor="center",
        bd=0,
    )
    muestra_color.pack(fill="x", pady=(8, 0))

    tarjeta_pantalla = ttk.Frame(panel_izquierdo, style="Card.TFrame", padding=12)
    tarjeta_pantalla.pack(fill="x", pady=(0, 10))
    ttk.Label(tarjeta_pantalla, text="LECTURA DE PANTALLA", style="CardTitle.TLabel").pack(
        anchor="w"
    )
    ttk.Label(
        tarjeta_pantalla,
        text="Monitor principal · intensidad amplificada hasta 300%",
        style="CardText.TLabel",
    ).pack(anchor="w", pady=(3, 5))
    control_intensidad = tk.Scale(
        tarjeta_pantalla,
        from_=100,
        to=300,
        orient="horizontal",
        resolution=10,
        variable=intensidad,
        showvalue=True,
        bg=tarjeta,
        fg=texto,
        troughcolor="#41454e",
        activebackground=acento,
        highlightthickness=0,
        bd=0,
        length=320,
    )
    control_intensidad.pack(fill="x")
    botones_pantalla = ttk.Frame(tarjeta_pantalla, style="Card.TFrame")
    botones_pantalla.pack(fill="x", pady=(6, 0))
    iniciar = ttk.Button(botones_pantalla, text="Iniciar lectura", style="Primary.TButton")
    detener_boton = ttk.Button(
        botones_pantalla,
        text="Detener",
        style="Secondary.TButton",
        state="disabled",
    )
    iniciar.pack(side="left", fill="x", expand=True, padx=(0, 5))
    detener_boton.pack(side="left", fill="x", expand=True, padx=(5, 0))

    tarjeta_manual = ttk.Frame(panel_derecho, style="Card.TFrame", padding=12)
    tarjeta_manual.pack(fill="both", expand=True)
    ttk.Label(tarjeta_manual, text="COLOR MANUAL", style="CardTitle.TLabel").pack(anchor="w")
    ttk.Label(
        tarjeta_manual,
        text="Tono en el aro; saturación y brillo dentro del triángulo.",
        style="CardText.TLabel",
    ).pack(anchor="w", pady=(3, 4))

    selector_color = None

    def actualizar_muestra_manual():
        rgb = selector_color.get_rgb()
        hex_color = "#{:02x}{:02x}{:02x}".format(*rgb)
        luminancia = (rgb[0] * 299 + rgb[1] * 587 + rgb[2] * 114) / 1000
        muestra_color.configure(bg=hex_color, fg="#17191e" if luminancia > 145 else "#ffffff")
        color_texto.set(f"HUE {selector_color.hue:.0f}°  ·  {hex_color.upper()}")

    selector_color = SelectorColor(tarjeta_manual, actualizar_muestra_manual)
    selector_color.pack(fill="both", expand=True, pady=(0, 4))
    aplicar_hue = ttk.Button(
        tarjeta_manual,
        text="Aplicar color manual",
        style="Primary.TButton",
    )
    aplicar_hue.pack(fill="x", pady=(4, 0))

    distribucion_actual = [True]

    def ajustar_distribucion(evento):
        dos_columnas = evento.width >= 760
        if dos_columnas == distribucion_actual[0]:
            return
        distribucion_actual[0] = dos_columnas
        if dos_columnas:
            contenido.columnconfigure(0, weight=1)
            contenido.columnconfigure(1, weight=1)
            contenido.rowconfigure(0, weight=1)
            contenido.rowconfigure(1, weight=0)
            panel_izquierdo.grid_configure(
                row=0,
                column=0,
                columnspan=1,
                sticky="nsew",
                padx=(0, 8),
                pady=0,
            )
            panel_derecho.grid_configure(
                row=0,
                column=1,
                columnspan=1,
                sticky="nsew",
                padx=(8, 0),
                pady=0,
            )
        else:
            contenido.columnconfigure(0, weight=1)
            contenido.columnconfigure(1, weight=0)
            contenido.rowconfigure(0, weight=0)
            contenido.rowconfigure(1, weight=1)
            panel_izquierdo.grid_configure(
                row=0,
                column=0,
                columnspan=2,
                sticky="ew",
                padx=0,
                pady=0,
            )
            panel_derecho.grid_configure(
                row=1,
                column=0,
                columnspan=2,
                sticky="nsew",
                padx=0,
                pady=(10, 0),
            )

    contenido.bind("<Configure>", ajustar_distribucion)

    loop = asyncio.new_event_loop()
    luz = None
    tarea_inicio = None
    tarea_lectura = None
    tarea_aplicacion = None
    detener_lectura_evento = None
    cerrando = False
    cierre_en_curso = False

    def ejecutar_loop():
        asyncio.set_event_loop(loop)
        loop.run_forever()
        pendientes = asyncio.all_tasks(loop)
        for tarea in pendientes:
            tarea.cancel()
        if pendientes:
            loop.run_until_complete(asyncio.gather(*pendientes, return_exceptions=True))
        loop.close()

    threading.Thread(target=ejecutar_loop, daemon=True).start()

    async def asegurar_conexion():
        nonlocal luz
        if luz is None:
            luz = await conectar(lambda mensaje: eventos.put(("estado", mensaje)))
        return luz

    async def iniciar_lectura_async(nivel_intensidad):
        nonlocal tarea_inicio, tarea_lectura, detener_lectura_evento
        if cerrando:
            return
        tarea_inicio = asyncio.current_task()
        detener_lectura_evento = asyncio.Event()
        try:
            dispositivo = await asegurar_conexion()
            if cerrando or detener_lectura_evento.is_set():
                return
            eventos.put(("estado", "Conectado. Leyendo la pantalla..."))
            eventos.put(("leyendo", True))
            tarea_lectura = asyncio.create_task(
                sincronizar_pantalla(
                    dispositivo,
                    nivel_intensidad,
                    1,
                    detener_lectura_evento.is_set,
                    lambda rgb: eventos.put(("color", rgb)),
                )
            )
            await tarea_lectura
        finally:
            tarea_lectura = None
            detener_lectura_evento = None
            tarea_inicio = None
            eventos.put(("leyendo", False))

    async def detener_lectura_async():
        if detener_lectura_evento is not None:
            detener_lectura_evento.set()
        if tarea_inicio is not None:
            await tarea_inicio

    async def aplicar_hue_async(hue, saturacion, valor):
        nonlocal tarea_aplicacion
        if cerrando:
            return
        tarea_aplicacion = asyncio.current_task()
        try:
            dispositivo = await asegurar_conexion()
            if cerrando:
                return
            rgb = tuple(
                int(round(componente * 255))
                for componente in colorsys.hsv_to_rgb(
                    (hue % 360) / 360,
                    saturacion,
                    valor,
                )
            )
            await poner(
                dispositivo,
                [
                    (DP_SWITCH, T.DT_BOOL, True),
                    (DP_MODE, T.DT_ENUM, 1),
                    (DP_BRIGHT, T.DT_VALUE, 1000),
                    (DP_COLOUR, T.DT_STRING, cadena_hsv(hue, saturacion, valor)),
                ],
            )
            eventos.put(("color", rgb))
            eventos.put(("estado", "Color manual aplicado. Ajusta el selector para cambiarlo."))
        finally:
            tarea_aplicacion = None

    async def cerrar_sesion():
        nonlocal luz, cerrando
        cerrando = True
        try:
            if detener_lectura_evento is not None:
                detener_lectura_evento.set()
            if tarea_inicio is not None:
                await tarea_inicio
            if tarea_aplicacion is not None:
                await tarea_aplicacion
        finally:
            if luz is not None:
                await luz.stop()
                luz = None

    def reportar_fallo(futuro):
        try:
            futuro.result()
        except SystemExit as exc:
            eventos.put(("error", str(exc) or "No se pudo iniciar la conexión."))
        except Exception as exc:
            eventos.put(("error", f"{type(exc).__name__}: {exc}"))

    def iniciar_lectura():
        iniciar.configure(state="disabled")
        detener_boton.configure(state="normal")
        control_intensidad.configure(state="disabled")
        selector_color.set_enabled(False)
        aplicar_hue.configure(state="disabled")
        estado.set("Iniciando conexión Bluetooth...")
        futuro = asyncio.run_coroutine_threadsafe(
            iniciar_lectura_async(intensidad.get() / 100),
            loop,
        )
        futuro.add_done_callback(reportar_fallo)

    def detener_lectura():
        detener_boton.configure(state="disabled")
        estado.set("Deteniendo la lectura...")
        futuro = asyncio.run_coroutine_threadsafe(detener_lectura_async(), loop)
        futuro.add_done_callback(reportar_fallo)

    def aplicar_color_manual():
        iniciar.configure(state="disabled")
        aplicar_hue.configure(state="disabled")
        selector_color.set_enabled(False)
        control_intensidad.configure(state="disabled")
        estado.set("Aplicando el color manual...")
        seleccion = selector_color.get_color()
        futuro = asyncio.run_coroutine_threadsafe(
            aplicar_hue_async(*seleccion),
            loop,
        )

        def al_terminar(futuro):
            reportar_fallo(futuro)
            eventos.put(("aplicacion_terminada", None))

        futuro.add_done_callback(al_terminar)

    def terminar_cierre(futuro):
        reportar_fallo(futuro)
        eventos.put(("cerrado", None))
        loop.call_soon_threadsafe(loop.stop)

    def cerrar():
        nonlocal cierre_en_curso
        if cierre_en_curso:
            return
        cierre_en_curso = True
        detener_boton.configure(state="disabled")
        iniciar.configure(state="disabled")
        aplicar_hue.configure(state="disabled")
        estado.set("Cerrando conexión...")
        futuro = asyncio.run_coroutine_threadsafe(cerrar_sesion(), loop)
        futuro.add_done_callback(terminar_cierre)

    def actualizar_interfaz():
        try:
            while True:
                tipo, valor = eventos.get_nowait()
                if tipo == "estado":
                    estado.set(valor)
                elif tipo == "color":
                    hex_color = "#{:02x}{:02x}{:02x}".format(*valor)
                    muestra_color.configure(bg=hex_color)
                    color_texto.set(f"Color detectado: {hex_color.upper()}")
                elif tipo == "leyendo":
                    if valor:
                        iniciar.configure(state="disabled")
                        detener_boton.configure(state="normal")
                        control_intensidad.configure(state="disabled")
                        selector_color.set_enabled(False)
                        aplicar_hue.configure(state="disabled")
                    else:
                        iniciar.configure(state="normal")
                        detener_boton.configure(state="disabled")
                        control_intensidad.configure(state="normal")
                        selector_color.set_enabled(True)
                        aplicar_hue.configure(state="normal")
                        if not estado.get().startswith("Error:"):
                            estado.set(
                                "Lectura detenida. Ajusta el selector y aplica el color manual."
                            )
                elif tipo == "error":
                    estado.set(f"Error: {valor}")
                elif tipo == "aplicacion_terminada":
                    iniciar.configure(state="normal")
                    control_intensidad.configure(state="normal")
                    selector_color.set_enabled(True)
                    aplicar_hue.configure(state="normal")
                elif tipo == "cerrado":
                    root.destroy()
                    return
        except queue.Empty:
            pass
        root.after(100, actualizar_interfaz)

    iniciar.configure(command=iniciar_lectura)
    detener_boton.configure(command=detener_lectura)
    aplicar_hue.configure(command=aplicar_color_manual)
    root.protocol("WM_DELETE_WINDOW", cerrar)
    actualizar_muestra_manual()
    actualizar_interfaz()
    root.mainloop()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("comando", choices=["diag", "test", "pantalla", "interfaz"])
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--brillo", type=int, default=100)
    ap.add_argument("--monitor", type=int, default=1)
    a = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if a.debug else logging.ERROR)
    if a.comando == "interfaz":
        aplicacion = Path(__file__).with_name("LuzAmbientalApp.java")
        if not aplicacion.exists():
            sys.exit(f"No encuentro la interfaz Java en {aplicacion}.")
        resultado = subprocess.run(
            ["java", str(aplicacion)],
            cwd=Path(__file__).parent.parent,
            check=False,
        )
        if resultado.returncode:
            sys.exit(f"La interfaz Java finalizó con el código {resultado.returncode}.")
        return

    try:
        luz = await conectar()
    except ConexionPerdida as exc:
        sys.exit(str(exc))
    try:
        if a.comando == "diag":
            await cmd_diag(luz)
        elif a.comando == "test":
            await cmd_test(luz)
        else:
            await cmd_pantalla(luz, max(1, min(100, a.brillo)) / 100, a.monitor)
    finally:
        await luz.stop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nDetenido.")
