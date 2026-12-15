"""
Extrae de un registro Bluetooth HCI de Android (btsnoop_hci.log) solo lo que
tiene que ver con la tira LED, para poder compartir un informe pequeno y sin
el resto del trafico Bluetooth del celular.

Uso:
    python extraer_btsnoop.py ruta\\btsnoop_hci.log
    python extraer_btsnoop.py ruta\\btsnoop_hci.log --mac DC:23:4E:7D:B2:7E

Crea informe_tira.txt junto al registro. Ese informe es lo unico que hay que enviar.

Que muestra:
  - ANUNCIOS de la tira (solo cuando cambian), con la hora.
  - CONEXIONES del celular a la tira y toda la conversacion GATT/ATT.
  - COMANDOS DE ANUNCIO que emite el propio celular (si la app controla la tira
    por difusion en lugar de por conexion).
"""
import argparse
import datetime
import struct
import sys
from pathlib import Path

MAC_POR_DEFECTO = "DC:23:4E:7D:B2:7E"
EPOCH_DELTA = 0x00DCDDB30F2F8000  # microsegundos entre el anio 0 y 1970

ATT_NOMBRES = {
    0x01: "Error", 0x02: "MTU req", 0x03: "MTU resp", 0x04: "FindInfo req",
    0x05: "FindInfo resp", 0x08: "ReadByType req", 0x09: "ReadByType resp",
    0x0A: "Read req", 0x0B: "Read resp", 0x10: "ReadByGroup req",
    0x11: "ReadByGroup resp", 0x12: "WRITE req", 0x13: "Write resp",
    0x16: "PrepareWrite", 0x17: "ExecWrite", 0x1B: "NOTIFICACION",
    0x1D: "Indication", 0x1E: "Confirmation", 0x52: "WRITE cmd",
}
TIPOS_AD = {
    0x01: "flags", 0x02: "uuid16", 0x03: "uuid16", 0x08: "nombre", 0x09: "nombre",
    0x16: "datos_servicio", 0xFF: "fabricante",
}


def hx(b):
    return bytes(b).hex().upper()


def direccion(b6):
    return ":".join(f"{x:02X}" for x in reversed(b6))


def fmt_uuid(b):
    if len(b) == 2:
        return f"0x{struct.unpack('<H', b)[0]:04X}"
    h = bytes(reversed(b)).hex()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def decodificar_ad(datos):
    salida, i = [], 0
    while i < len(datos):
        n = datos[i]
        if n == 0 or i + 1 + n > len(datos):
            break
        tipo, cuerpo = datos[i + 1], datos[i + 2:i + 1 + n]
        if tipo == 0xFF and len(cuerpo) >= 2:
            salida.append(f"fabricante id=0x{struct.unpack('<H', cuerpo[:2])[0]:04X} datos={hx(cuerpo[2:])}")
        else:
            salida.append(f"{TIPOS_AD.get(tipo, f'tipo{tipo:02X}')}={hx(cuerpo)}")
        i += 1 + n
    return " | ".join(salida)


def leer_registros(ruta):
    datos = Path(ruta).read_bytes()
    if datos[:8] != b"btsnoop\x00":
        sys.exit("Ese archivo no es un registro btsnoop valido.")
    _, enlace = struct.unpack(">II", datos[8:16])
    if enlace not in (1001, 1002):
        sys.exit(f"Tipo de registro no soportado ({enlace}).")
    pos = 16
    while pos + 24 <= len(datos):
        _, incl, flags, _, ts = struct.unpack(">IIIIq", datos[pos:pos + 24])
        pos += 24
        paquete = datos[pos:pos + incl]
        pos += incl
        enviado = (flags & 1) == 0
        if enlace == 1002:
            if not paquete:
                continue
            tipo, cuerpo = paquete[0], paquete[1:]
        else:
            tipo = (1 if enviado else 4) if flags & 2 else 2
            cuerpo = paquete
        hora = datetime.datetime.fromtimestamp((ts - EPOCH_DELTA) / 1e6)
        yield hora, enviado, tipo, cuerpo


class Analisis:
    def __init__(self, mac):
        self.mac = mac.upper()
        self.lineas = []
        self.handles = {}          # handle de conexion -> direccion
        self.uuid_handle = {}      # handle ATT -> uuid
        self.ultimo_anuncio = None
        self.repeticiones = 0
        self.n_anuncios_distintos = 0
        self.n_conexiones = 0
        self.n_escrituras = 0
        self.n_notif = 0
        self.n_cmd_anuncio = 0

    def p(self, hora, texto):
        self.lineas.append(f"{hora.strftime('%H:%M:%S.%f')[:-3]}  {texto}")

    def cerrar_anuncio(self):
        if self.repeticiones > 1:
            self.lineas.append(f"              (el mismo anuncio se repitio {self.repeticiones} veces)")
        self.repeticiones = 0

    # ---------- eventos y comandos HCI ----------
    def comando(self, hora, datos):
        if len(datos) < 3:
            return
        opcode = struct.unpack("<H", datos[:2])[0]
        par = datos[3:3 + datos[2]]
        if opcode in (0x2008, 0x2009) and par:
            tipo = "ANUNCIO propio" if opcode == 0x2008 else "RESP. DE ESCANEO propia"
            self.n_cmd_anuncio += 1
            self.p(hora, f"CELULAR -> {tipo}: {decodificar_ad(par[1:1 + par[0]])}  [{hx(par[1:1 + par[0]])}]")
        elif opcode in (0x2037, 0x2038) and len(par) >= 4:
            self.n_cmd_anuncio += 1
            self.p(hora, f"CELULAR -> ANUNCIO propio (ext.): {decodificar_ad(par[4:4 + par[3]])}  [{hx(par[4:4 + par[3]])}]")
        elif opcode == 0x200A and par:
            self.p(hora, f"CELULAR -> anuncio propio {'ACTIVADO' if par[0] else 'DESACTIVADO'}")
        elif opcode == 0x2039 and par:
            self.p(hora, f"CELULAR -> anuncio propio (ext.) {'ACTIVADO' if par[0] else 'DESACTIVADO'}")
        elif opcode == 0x200D and len(par) >= 13:
            d = direccion(par[6:12])
            if d == self.mac:
                self.p(hora, "CELULAR -> intenta CONECTAR con la tira")
        elif opcode == 0x2043 and len(par) >= 11:
            d = direccion(par[3:9])
            if d == self.mac:
                self.p(hora, "CELULAR -> intenta CONECTAR con la tira (ext.)")

    def evento(self, hora, datos):
        if len(datos) < 2:
            return
        codigo, par = datos[0], datos[2:2 + datos[1]]
        if codigo == 0x05 and len(par) >= 4:       # desconexion
            h = struct.unpack("<H", par[1:3])[0] & 0x0FFF
            if h in self.handles:
                self.p(hora, f"DESCONECTADO de la tira (motivo 0x{par[3]:02X})")
                del self.handles[h]
            return
        if codigo != 0x3E or not par:
            return
        sub = par[0]
        if sub in (0x01, 0x0A) and len(par) >= 11 and par[1] == 0:
            h = struct.unpack("<H", par[2:4])[0] & 0x0FFF
            d = direccion(par[6:12])
            if d == self.mac:
                self.handles[h] = d
                self.n_conexiones += 1
                self.cerrar_anuncio()
                self.p(hora, f"CONECTADO con la tira (handle 0x{h:04X})")
        elif sub == 0x02 and len(par) >= 2:
            pos = 2
            for _ in range(par[1]):
                if pos + 9 > len(par):
                    break
                d = direccion(par[pos + 2:pos + 8])
                n = par[pos + 8]
                datos_ad = par[pos + 9:pos + 9 + n]
                pos += 9 + n + 1
                if d == self.mac:
                    self.anuncio_tira(hora, datos_ad)
        elif sub == 0x0D and len(par) >= 2:
            pos = 2
            for _ in range(par[1]):
                if pos + 24 > len(par):
                    break
                d = direccion(par[pos + 3:pos + 9])
                n = par[pos + 23]
                datos_ad = par[pos + 24:pos + 24 + n]
                pos += 24 + n
                if d == self.mac:
                    self.anuncio_tira(hora, datos_ad)

    def anuncio_tira(self, hora, datos_ad):
        if datos_ad == self.ultimo_anuncio:
            self.repeticiones += 1
            return
        self.cerrar_anuncio()
        self.ultimo_anuncio = datos_ad
        self.repeticiones = 1
        self.n_anuncios_distintos += 1
        self.p(hora, f"ANUNCIO de la tira: {decodificar_ad(datos_ad)}")

    # ---------- ACL / ATT ----------
    def acl(self, hora, enviado, datos):
        if len(datos) < 8:
            return
        hf, _ = struct.unpack("<HH", datos[:4])
        h, pb = hf & 0x0FFF, (hf >> 12) & 3
        if h not in self.handles or pb not in (0, 2):
            return
        _, cid = struct.unpack("<HH", datos[4:8])
        if cid != 4:
            return
        self.att(hora, enviado, datos[8:])

    def att(self, hora, enviado, pdu):
        if not pdu:
            return
        op, cuerpo = pdu[0], pdu[1:]
        flecha = "CELULAR -> tira" if enviado else "tira -> CELULAR"
        nombre = ATT_NOMBRES.get(op, f"ATT 0x{op:02X}")
        if op == 0x11 and cuerpo:                    # servicios
            n = cuerpo[0]
            for i in range(1, len(cuerpo) - n + 1, n):
                ini, fin = struct.unpack("<HH", cuerpo[i:i + 4])
                self.p(hora, f"{flecha}  Servicio {fmt_uuid(cuerpo[i + 4:i + n])}  handles {ini:#06x}-{fin:#06x}")
        elif op == 0x09 and cuerpo:                  # caracteristicas
            n = cuerpo[0]
            for i in range(1, len(cuerpo) - n + 1, n):
                v = cuerpo[i + 2:i + n]
                if len(v) >= 5:
                    vh = struct.unpack("<H", v[1:3])[0]
                    self.uuid_handle[vh] = fmt_uuid(v[3:])
                    self.p(hora, f"{flecha}  Caracteristica {fmt_uuid(v[3:])}  handle {vh:#06x}  props 0x{v[0]:02X}")
        elif op in (0x12, 0x52, 0x1B, 0x1D, 0x0B, 0x0A) and cuerpo:
            if op in (0x12, 0x52):
                self.n_escrituras += 1
            if op == 0x1B:
                self.n_notif += 1
            if op in (0x0A, 0x0B):
                self.p(hora, f"{flecha}  {nombre}  {hx(cuerpo)}")
                return
            hd = struct.unpack("<H", cuerpo[:2])[0]
            uid = self.uuid_handle.get(hd, "?")
            self.p(hora, f"{flecha}  {nombre}  handle {hd:#06x} ({uid})  valor={hx(cuerpo[2:])}")
        elif op in (0x03, 0x02, 0x13, 0x01):
            self.p(hora, f"{flecha}  {nombre}  {hx(cuerpo)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("registro")
    ap.add_argument("--mac", default=MAC_POR_DEFECTO)
    a = ap.parse_args()

    an = Analisis(a.mac)
    total = 0
    for hora, enviado, tipo, cuerpo in leer_registros(a.registro):
        total += 1
        if tipo == 1 and enviado:
            an.comando(hora, cuerpo)
        elif tipo == 4:
            an.evento(hora, cuerpo)
        elif tipo == 2:
            an.acl(hora, enviado, cuerpo)
    an.cerrar_anuncio()

    resumen = [
        f"Informe de la tira {an.mac}  (paquetes en el registro: {total})",
        "",
        "RESUMEN",
        f"  conexiones del celular con la tira : {an.n_conexiones}",
        f"  escrituras ATT (celular -> tira)   : {an.n_escrituras}",
        f"  notificaciones (tira -> celular)   : {an.n_notif}",
        f"  anuncios distintos de la tira      : {an.n_anuncios_distintos}",
        f"  anuncios emitidos por el celular   : {an.n_cmd_anuncio}",
        "",
        "LINEA DE TIEMPO",
    ]
    texto = "\n".join(resumen + an.lineas) + "\n"
    salida = Path(a.registro).with_name("informe_tira.txt")
    salida.write_text(texto, encoding="utf-8")
    print(texto)
    print(f"Informe guardado en: {salida}")


if __name__ == "__main__":
    main()
