import asyncio
import base64
import sys
import threading

from .luz_dual import sincronizar_dual
from .luz_pantalla import (
    aplicar_rgb,
    capturar_previsualizacion,
    conectar,
    listar_monitores,
)
from .tira_beacon import DWELL_SERIE, PUERTO_TIRA, EmisorSerie, Tira, cmd_escuchar

# Pon False si no tienes la placa ESP32 y quieres usar solo el bombillo.
USAR_TIRA = True


_output_lock = threading.Lock()


def emitir(evento, valor=""):
    texto = str(valor).replace("\r", " ").replace("\n", " ")
    with _output_lock:
        sys.stdout.write(f"{evento}\t{texto}\n")
        sys.stdout.flush()


def _leer_comandos(loop, comandos):
    for linea in sys.stdin:
        try:
            loop.call_soon_threadsafe(comandos.put_nowait, linea.rstrip("\r\n"))
        except RuntimeError:
            return
    try:
        loop.call_soon_threadsafe(comandos.put_nowait, "CLOSE")
    except RuntimeError:
        pass


async def main():
    loop = asyncio.get_running_loop()
    comandos = asyncio.Queue()
    threading.Thread(
        target=_leer_comandos,
        args=(loop, comandos),
        daemon=True,
    ).start()

    emitir("READY")

    luz = None
    tarea_lectura = None
    detener_lectura = None
    tira = None
    tarea_color_tira = None
    tarea_escucha_tira = None
    monitores = []

    async def asegurar_tira():
        """La tira es opcional: si la placa no esta, todo sigue con el bombillo."""
        nonlocal tira
        if not USAR_TIRA or tira is not None:
            return
        emitir("STATUS", "Buscando la placa de la tira LED...")
        try:
            aviso = lambda mensaje: emitir("STATUS", mensaje)
            emisor = await loop.run_in_executor(None, lambda: EmisorSerie(PUERTO_TIRA, aviso))
            tira = Tira(emisor, dwell=DWELL_SERIE, notificar=aviso)
            if not tira.estado["sincronizado"]:
                emitir("STATUS", "Tira: contador sin sincronizar; la primera orden tardara ~30 s. "
                                 "Para evitarlo ejecuta: python -m Control.tira_beacon escuchar")
        except (Exception, SystemExit) as exc:
            tira = None
            emitir("STATUS", f"Tira LED no disponible: {exc} Se usara solo el bombillo.")

    async def cerrar_tira():
        nonlocal tira, tarea_color_tira
        if tarea_color_tira is not None and not tarea_color_tira.done():
            tarea_color_tira.cancel()
            await asyncio.gather(tarea_color_tira, return_exceptions=True)
        tarea_color_tira = None
        if tira is not None:
            tira.emisor.cerrar()
            tira = None

    async def color_tira(rgb):
        try:
            await tira.color_rgb(rgb, 1.0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            emitir("STATUS", f"Tira: {exc}")

    async def escuchar_tira():
        emitir("TIRA_LISTENING", "true")
        try:
            await cmd_escuchar(
                20,
                lambda mensaje: emitir("STATUS", mensaje),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            emitir("TIRA_LISTEN_ERROR", f"{type(exc).__name__}: {exc}")
        finally:
            emitir("TIRA_LISTENING", "false")

    async def asegurar_conexion():
        nonlocal luz
        if luz is None:
            luz = await conectar(
                lambda mensaje: emitir("STATUS", mensaje),
            )
            # Avisa a la interfaz si el enlace se cae o se recupera mas adelante.
            luz.al_cambiar_conexion = lambda activa: emitir(
                "CONNECTION", "true" if activa else "false"
            )
            emitir("CONNECTION", "true")
        elif not luz.conectado:
            await luz.conectar()
            emitir("CONNECTION", "true")
        return luz

    async def desconectar():
        nonlocal luz
        dispositivo = luz
        luz = None
        try:
            await parar_lectura()
            await cerrar_tira()
        finally:
            if dispositivo is not None:
                dispositivo.al_cambiar_conexion = None
                try:
                    await dispositivo.stop()
                finally:
                    emitir("CONNECTION", "false")
            else:
                emitir("CONNECTION", "false")

    def lectura_terminada(tarea):
        nonlocal tarea_lectura, detener_lectura
        if tarea_lectura is not tarea:
            return
        tarea_lectura = None
        detener_lectura = None
        if not tarea.cancelled():
            try:
                tarea.result()
            except Exception as exc:
                emitir("ERROR", f"{type(exc).__name__}: {exc}")
        emitir("READING", "false")

    async def parar_lectura():
        if tarea_lectura is not None and detener_lectura is not None:
            detener_lectura.set()
            await tarea_lectura

    async def aplicar_color(hex_color, ganancia):
        if tarea_lectura is not None:
            raise RuntimeError("Detén la lectura de pantalla antes de aplicar un color manual.")
        value = hex_color.removeprefix("#")
        if len(value) != 6:
            raise ValueError("El color debe tener el formato #RRGGBB.")
        try:
            rgb = tuple(int(value[index:index + 2], 16) for index in (0, 2, 4))
        except ValueError as exc:
            raise ValueError("El código de color no es hexadecimal válido.") from exc

        intensidad = max(100, min(1000, int(ganancia)))
        if luz is None:
            raise RuntimeError("Conecta el bombillo antes de aplicar colores.")
        await aplicar_rgb(luz, rgb, intensidad / 100)
        if tira is not None:
            nonlocal tarea_color_tira
            if tarea_color_tira is not None and not tarea_color_tira.done():
                tarea_color_tira.cancel()
            tarea_color_tira = asyncio.create_task(color_tira(rgb))
        emitir("APPLIED", "#" + value.upper())

    try:
        while True:
            linea = await comandos.get()
            partes = linea.split("\t")
            comando = partes[0].strip().upper()
            try:
                if comando == "CONNECT":
                    await asegurar_conexion()
                    emitir("CONNECTION", "true")
                    await asegurar_tira()
                elif comando == "DISCONNECT":
                    await desconectar()
                elif comando == "LISTEN_TIRA":
                    if tarea_escucha_tira is None or tarea_escucha_tira.done():
                        tarea_escucha_tira = asyncio.create_task(escuchar_tira())
                elif comando == "LIST_MONITORS":
                    monitores = listar_monitores()
                    emitir(
                        "MONITORS",
                        ";".join(
                            f"{indice}|{ancho}x{alto}"
                            for indice, ancho, alto in monitores
                        ),
                    )
                elif comando == "PREVIEW":
                    if len(partes) != 2:
                        raise ValueError("Falta el número de pantalla para la vista previa.")
                    monitor = int(partes[1])
                    imagen = capturar_previsualizacion(monitor)
                    emitir(
                        "PREVIEW",
                        f"{monitor}\t{base64.b64encode(imagen).decode('ascii')}",
                    )
                elif comando == "START":
                    if tarea_lectura is not None:
                        continue
                    if luz is None:
                        raise RuntimeError("Conecta el bombillo antes de iniciar la lectura.")
                    intensidad = max(100, min(1000, int(partes[1])))
                    monitor = int(partes[2]) if len(partes) > 2 else 1
                    if monitor != 0 and monitor not in {entrada[0] for entrada in monitores}:
                        raise ValueError("La pantalla seleccionada no está disponible.")
                    detener_lectura = asyncio.Event()
                    tarea_lectura = asyncio.create_task(
                        sincronizar_dual(
                            luz,
                            tira,
                            intensidad / 100,
                            monitor,
                            detener_lectura.is_set,
                            lambda rgb: emitir(
                                "COLOR",
                                "#{:02X}{:02X}{:02X}".format(*rgb),
                            ),
                            lambda mensaje: emitir("STATUS", mensaje),
                        )
                    )
                    tarea_lectura.add_done_callback(lectura_terminada)
                    emitir("READING", "true")
                elif comando == "STOP":
                    await parar_lectura()
                elif comando == "COLOR":
                    if len(partes) != 3:
                        raise ValueError("Falta el código HEX o la intensidad.")
                    await aplicar_color(partes[1], partes[2])
                elif comando == "CLOSE":
                    break
                else:
                    raise ValueError(f"Comando desconocido: {comando}")
            except SystemExit as exc:
                if comando == "CONNECT":
                    emitir("CONNECTION", "false")
                emitir("ERROR", str(exc) or "No se pudo conectar al bombillo.")
            except Exception as exc:
                if comando == "CONNECT":
                    emitir("CONNECTION", "false")
                if comando == "PREVIEW":
                    monitor = partes[1] if len(partes) > 1 else ""
                    emitir("PREVIEW_ERROR", f"{monitor}\t{type(exc).__name__}: {exc}")
                    continue
                emitir("ERROR", f"{type(exc).__name__}: {exc}")
    finally:
        if tarea_escucha_tira is not None and not tarea_escucha_tira.done():
            tarea_escucha_tira.cancel()
            await asyncio.gather(tarea_escucha_tira, return_exceptions=True)
        if tarea_lectura is not None:
            try:
                await parar_lectura()
            except Exception as exc:
                emitir("ERROR", f"{type(exc).__name__}: {exc}")
        await cerrar_tira()
        if luz is not None:
            try:
                await luz.stop()
            except Exception as exc:
                emitir("ERROR", f"{type(exc).__name__}: {exc}")
        emitir("CLOSED")


if __name__ == "__main__":
    asyncio.run(main())
