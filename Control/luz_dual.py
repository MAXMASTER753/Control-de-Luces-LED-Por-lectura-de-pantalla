"""
Sincroniza el BOMBILLO y la TIRA LED con una sola captura de pantalla.

  - El bombillo usa el Bluetooth del PC (luz_pantalla.sincronizar_pantalla).
  - La tira usa la placa ESP32 por USB (tira_beacon).
  - Cada dispositivo corre a su propio ritmo: la tira tarda ~0,35 s por orden y el bombillo
    no tiene que esperarla. Si la placa falla, el bombillo sigue funcionando.

Uso por consola (desde la carpeta principal):
    python -m Control.luz_dual [--brillo 100] [--monitor 1] [--puerto auto] [--sin-tira]
"""
import argparse
import asyncio
import colorsys
import logging
import sys
import time

from .luz_pantalla import ConexionPerdida, conectar, sincronizar_pantalla
from .tira_beacon import (
    DWELL_SERIE,
    PUERTO_TIRA,
    EmisorSerie,
    ErrorPlaca,
    Tira,
    _distancia_hsv,
    corregir_tono,
    cuerpo_color,
    cuerpo_encendido,
)

LOG = logging.getLogger("luz")


class ObjetivoColor:
    """Ultimo color calculado por la lectura de pantalla (el ultimo gana)."""

    def __init__(self):
        self.valor = None

    def fijar(self, rgb, nivel):
        self.valor = (tuple(rgb), nivel)

    def leer(self):
        return self.valor


def hsv_tira(rgb, nivel):
    """(tono 0..360, saturacion 0..100, brillo 1..100) a partir del color y el nivel 10..1000."""
    h, s, _ = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    return (
        int(round(h * 360)) % 361,
        int(round(s * 100)),
        max(1, min(100, int(round(nivel / 10)))),
    )


async def _dormir(segundos, debe_detener):
    fin = time.monotonic() + segundos
    while time.monotonic() < fin and not debe_detener():
        await asyncio.sleep(0.2)


async def lazo_tira(tira, objetivo, debe_detener, informar):
    """Manda a la tira el ultimo color cada vez que cambia. Nunca termina por un error."""
    loop = asyncio.get_running_loop()
    arrancada = False
    ultimo = None
    espera = 1.0
    ultimo_aviso = 0.0
    while not debe_detener():
        try:
            if not arrancada:
                await tira.enviar(cuerpo_encendido(True), debe_detener)
                arrancada = True
                continue
            lectura = objetivo.leer()
            if lectura is None:
                await asyncio.sleep(0.05)
                continue
            nuevo = hsv_tira(*lectura)
            if ultimo is None or _distancia_hsv(nuevo, ultimo) >= 1.0:
                await tira.enviar(cuerpo_color(corregir_tono(nuevo[0]), nuevo[1], nuevo[2]), debe_detener)
                ultimo = nuevo
                espera = 1.0
            else:
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOG.warning("Tira: %s: %s", type(exc).__name__, exc)
            if time.monotonic() - ultimo_aviso > 10:
                informar(f"Tira: {exc} Reintentando...")
                ultimo_aviso = time.monotonic()
            await _dormir(espera, debe_detener)
            espera = min(espera * 2, 10.0)
            reabrir = getattr(tira.emisor, "reabrir", None)
            if reabrir is not None and not debe_detener():
                try:
                    await loop.run_in_executor(None, reabrir)
                except Exception as exc2:
                    LOG.warning("Tira: no se pudo reabrir la placa: %s", exc2)
            ultimo = None          # tras un fallo se vuelve a mandar el color actual


async def sincronizar_dual(luz, tira, ganancia, monitor, debe_detener,
                           color_actualizado=None, estado=None):
    """Igual que sincronizar_pantalla, pero tambien alimenta la tira si hay una (tira != None)."""
    if tira is None:
        return await sincronizar_pantalla(luz, ganancia, monitor, debe_detener, color_actualizado, estado)
    informar = estado or (lambda mensaje: None)
    objetivo = ObjetivoColor()
    tarea = asyncio.create_task(lazo_tira(tira, objetivo, debe_detener, informar))
    try:
        await sincronizar_pantalla(
            luz, ganancia, monitor, debe_detener, color_actualizado, estado,
            observador=objetivo.fijar,
        )
    finally:
        try:
            await asyncio.wait_for(asyncio.shield(tarea), 1.5)     # termina sola al detener
        except asyncio.TimeoutError:
            tarea.cancel()
        except BaseException:
            tarea.cancel()
            raise
        finally:
            await asyncio.gather(tarea, return_exceptions=True)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--brillo", type=int, default=100, help="ganancia en % (100 a 1000)")
    ap.add_argument("--monitor", type=int, default=1)
    ap.add_argument("--puerto", default=PUERTO_TIRA)
    ap.add_argument("--sin-tira", action="store_true")
    a = ap.parse_args()

    try:
        luz = await conectar(print)
    except ConexionPerdida as exc:
        sys.exit(str(exc))
    tira = None
    if not a.sin_tira:
        try:
            loop = asyncio.get_running_loop()
            emisor = await loop.run_in_executor(None, lambda: EmisorSerie(a.puerto))
            tira = Tira(emisor, dwell=DWELL_SERIE)
        except (ErrorPlaca, SystemExit) as exc:
            print(f"Tira LED no disponible ({exc}). Se usara solo el bombillo.")
    print("Sincronizando con la pantalla. Ctrl+C para detener.")
    try:
        await sincronizar_dual(luz, tira, max(1, min(1000, a.brillo)) / 100, a.monitor,
                               lambda: False, None, print)
    finally:
        await luz.stop()
        if tira is not None:
            tira.emisor.cerrar()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nDetenido.")
