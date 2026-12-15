"""
Explorador de la tira LED ("Luces del PC").

Averigua dos cosas, sin usar ninguna clave:
  1) Que anuncia la tira por Bluetooth y si acepta conexiones.
  2) Que servicios y caracteristicas expone al conectarse.

Uso (desde cualquier carpeta):
    python explorar_tira.py

Antes de ejecutarlo:
  - La tira encendida y cerca del PC.
  - App Tuya cerrada y Bluetooth del celular apagado.
  - El bombillo puede estar encendido: se ignora.

El resultado se imprime y tambien se guarda en explorar_tira.txt (junto al script).
"""
import asyncio
import time
from pathlib import Path

from bleak import BleakClient, BleakScanner

MAC = "DC:23:4E:7D:B2:7E"
SALIDA = Path(__file__).with_name("explorar_tira.txt")
SEGUNDOS_ESCANEO = 15

TIPOS_ADV = {
    0: "conectable",
    1: "conectable dirigido",
    2: "escaneable (no conectable)",
    3: "NO conectable",
    4: "respuesta de escaneo",
}

_lineas = []


def p(texto=""):
    print(texto)
    _lineas.append(str(texto))


def hex_(datos):
    return bytes(datos).hex().upper()


async def escanear():
    """Escucha los anuncios de la familia DC:23:xx (la tira y el bombillo)."""
    vistos = {}

    def al_detectar(dispositivo, datos):
        direccion = dispositivo.address.upper()
        if not direccion.startswith("DC:23:"):
            return
        entrada = vistos.setdefault(direccion, {"n": 0, "tipos": set(), "ultimo": None})
        entrada["n"] += 1
        entrada["ultimo"] = (dispositivo, datos)
        try:  # solo existe en Windows
            tipo = int(datos.platform_data[1].advertisement_type)
            entrada["tipos"].add(TIPOS_ADV.get(tipo, f"tipo {tipo}"))
        except Exception:
            pass

    p(f"== Fase 1: escuchando anuncios Bluetooth ({SEGUNDOS_ESCANEO} s) ==")
    async with BleakScanner(detection_callback=al_detectar):
        await asyncio.sleep(SEGUNDOS_ESCANEO)
    return vistos


def mostrar_anuncios(vistos):
    if MAC not in vistos:
        p(f"\nNO se vio la tira ({MAC}) anunciandose.")
        p("Revisa que este encendida y cerca, y que la app Tuya este cerrada.")
    for direccion in sorted(vistos, key=lambda d: d != MAC):
        e = vistos[direccion]
        dispositivo, datos = e["ultimo"]
        etiqueta = "  <-- LA TIRA" if direccion == MAC else ""
        p(f"\nDispositivo {direccion}{etiqueta}")
        p(f"  anuncios recibidos : {e['n']}")
        p(f"  nombre             : {datos.local_name or dispositivo.name or '(sin nombre)'}")
        p(f"  senal              : {datos.rssi} dBm")
        if e["tipos"]:
            p(f"  tipo de anuncio    : {', '.join(sorted(e['tipos']))}")
        p(f"  servicios anunciados: {list(datos.service_uuids) or '(ninguno)'}")
        if datos.service_data:
            for uuid, valor in datos.service_data.items():
                p(f"  datos de servicio  : {uuid} = {hex_(valor)}")
        for empresa, valor in datos.manufacturer_data.items():
            p(f"  datos de fabricante: id 0x{empresa:04X} = {hex_(valor)}")


async def conectar_y_listar():
    p(f"\n== Fase 2: intentando conectar a {MAC} ==")
    for intento in range(1, 4):
        p(f"Intento {intento}/3 (hasta 20 s)...")
        try:
            async with BleakClient(MAC, timeout=20) as cliente:
                p("CONECTADO. Servicios y caracteristicas:")
                uuids = set()
                for servicio in cliente.services:
                    uuids.add(servicio.uuid.lower())
                    p(f"  Servicio {servicio.uuid}")
                    for car in servicio.characteristics:
                        uuids.add(car.uuid.lower())
                        p(f"      {car.uuid}  {','.join(car.properties)}")
                # Lecturas inofensivas de informacion del dispositivo
                for corto, nombre in (("2a00", "nombre"), ("2a24", "modelo"),
                                      ("2a26", "firmware"), ("2a29", "fabricante")):
                    uuid = f"0000{corto}-0000-1000-8000-00805f9b34fb"
                    try:
                        valor = await asyncio.wait_for(cliente.read_gatt_char(uuid), 5)
                        p(f"  {nombre}: {bytes(valor).decode(errors='replace')}")
                    except Exception:
                        pass
                return uuids
        except Exception as exc:
            p(f"  No conecto: {type(exc).__name__}: {exc}")
            await asyncio.sleep(2)
    return None


def veredicto(uuids):
    p("\n== Resultado ==")
    if uuids is None:
        p("La tira NO acepta conexion directa desde el PC (al menos ahora).")
        p("Posibles causas: es un nodo Mesh que solo anuncia sin aceptar conexiones, o")
        p("esta ocupada con otro dispositivo (celular, app Tuya, un gateway).")
        return
    if "0000a201-0000-1000-8000-00805f9b34fb" in uuids and \
            "00002b11-0000-1000-8000-00805f9b34fb" in uuids:
        p("MISMO PROTOCOLO QUE EL BOMBILLO (servicio A201). Se puede reutilizar el codigo.")
    elif any(u.startswith("00010203-0405-0607-0809-0a0b0c0d1910") for u in uuids):
        p("Parece una red Telink Mesh (servicio ...1910). Requiere otro protocolo.")
    elif "00001827-0000-1000-8000-00805f9b34fb" in uuids or \
            "00001828-0000-1000-8000-00805f9b34fb" in uuids:
        p("Parece Bluetooth SIG Mesh (servicio 1827/1828). Requiere otro protocolo.")
    else:
        p("Servicios no reconocidos: envia este informe para analizarlo.")


async def main():
    p(f"Explorador de tira LED - {time.strftime('%Y-%m-%d %H:%M:%S')}")
    vistos = await escanear()
    mostrar_anuncios(vistos)
    uuids = await conectar_y_listar()
    veredicto(uuids)
    try:
        SALIDA.write_text("\n".join(_lineas), encoding="utf-8")
        p(f"\nInforme guardado en: {SALIDA}")
    except OSError:
        pass


if __name__ == "__main__":
    asyncio.run(main())
