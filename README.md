# Luces ambientales del PC

El proyecto lee el color de la pantalla y lo sincroniza con un bombillo Tuya y, opcionalmente, con una tira LED Tuya. Se ejecuta desde la carpeta raíz del proyecto.

## Requisitos

- Windows con Bluetooth.
- Python 3.10 o superior.
- Para controlar la tira LED: una placa ESP32 y un cable USB de datos.
- Para usar la interfaz gráfica Java: Java 11 o superior.

Instala las dependencias de Python desde la carpeta del proyecto:

```powershell
python -m pip install bleak bleak-retry-connector pycryptodome mss numpy pillow pyserial
```

El archivo `Control/Devide 1/devices.json` contiene las claves locales de los dispositivos. Debe estar presente y no se debe compartir ni publicar.

## Configuración de la tira LED (solo una vez)

Para usar la tira LED se necesita un ESP32; en este proyecto se utilizó una placa **ESP32 DevKit V1**. La placa emite por Bluetooth las señales que prepara el PC.

1. Instala Arduino IDE 2.x.
2. En **Archivo > Preferencias**, agrega esta URL en **Gestor de URLs adicionales de tarjetas**:
   `https://espressif.github.io/arduino-esp32/package_esp32_index.json`
3. En **Herramientas > Placa > Gestor de tarjetas**, instala **esp32 by Espressif Systems**, versión 2.0.x.
4. En **Herramientas > Administrar bibliotecas**, instala **NimBLE-Arduino**, de h2zero, versión 1.4.x (no la 2.x).
5. Abre `Firmware/tira_emisor/tira_emisor.ino`. Selecciona **ESP32 Dev Module** como placa y el puerto COM de la ESP32.
6. Sube el programa. Si queda en “Connecting...”, mantén pulsado el botón **BOOT** hasta que comience la carga.
7. Opcionalmente, comprueba la placa desde el Monitor Serie a 115200 baudios: debe mostrar `LISTO tira_emisor v1` y responder `PONG` al enviar `PING`. Cierra el Monitor Serie al terminar para liberar el puerto.

La instalación de la placa y la carga del programa se hacen una sola vez. Después, conecta la ESP32 por USB al PC cuando quieras usar la tira.

## Uso de la tira LED y el bombillo

### Bombillo y tira LED a la vez

Antes del primer uso de la tira, sincroniza su contador con la aplicación Tuya:

1. Abre **TuyaAPP** y deja la aplicación funcionando.
2. Desde la carpeta raíz del proyecto, inicia la escucha:

   ```powershell
   python -m Control.tira_beacon escuchar --segundos 20
   ```

3. **Mientras la escucha sigue activa y sin detenerla**, cambia una vez el estado o el color de la tira desde TuyaAPP. La escucha dura 20 segundos y guarda la sincronización.
4. Conecta la ESP32 al PC por USB y cierra el Monitor Serie de Arduino IDE si estuviera abierto.
5. Inicia el programa dual:

   ```powershell
   python -m Control.luz_dual
   ```

El programa lee la pantalla y envía el color al bombillo y a la tira. Presiona `Ctrl+C` para detenerlo. La escucha de TuyaAPP solo es necesaria para sincronizar la tira; si el contador se pierde o queda desfasado, vuelve a realizarla.

### Usar solo la tira LED

Con la ESP32 conectada, ejecuta:

```powershell
python -m Control.tira_beacon test --puerto auto
```

Para sincronizar la tira continuamente con la pantalla, en lugar de ejecutar la prueba:

```powershell
python -m Control.tira_beacon pantalla --puerto auto
```

### Usar solo el bombillo

No hace falta ejecutar el comando de escucha ni tener una ESP32. Para probar el bombillo:

```powershell
python -m Control.luz_pantalla test
```

Para sincronizarlo continuamente con la pantalla:

```powershell
python -m Control.luz_pantalla pantalla
```

### Interfaz gráfica

También se puede iniciar la interfaz con `Control/iniciar_luz_java.bat`. Requiere Java 11 o superior y se abre sin dejar visible la ventana de CMD. La interfaz permite seleccionar una pantalla y ver una vista previa antes de iniciar la lectura. Antes de iniciar la lectura, pulsa **Escuchar TuyaAPP (20 s)** en la sección de conexión y, mientras escucha, cambia el estado o el color de la tira desde TuyaAPP. Al terminar, conecta el bombillo y comienza la lectura de pantalla; la interfaz usará también la tira si la ESP32 está conectada. Si no se tiene una ESP32, la interfaz puede utilizar únicamente el bombillo.

## Corrección de colores de la tira

En `Control/tira_beacon.py` ya existe una corrección para las tiras cuyos cables verde y azul vienen intercambiados de fábrica: la función `corregir_tono` intercambia esos tonos para que los colores mostrados coincidan con los de la pantalla. No es necesario cambiar esa configuración para este montaje.

## Solución de problemas

- Si `--puerto auto` no encuentra la ESP32, indica el puerto manualmente, por ejemplo `--puerto COM5`.
- Si la tira no responde al iniciar, repite la escucha de 20 segundos con TuyaAPP abierta y cambia la tira durante la escucha.
- Si quieres usar únicamente el bombillo y la interfaz intenta buscar la tira, configura `USAR_TIRA = False` en `Control/luz_backend.py`.
