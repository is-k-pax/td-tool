# automap

Mapeo automático de uno o varios proyectores sobre las paredes de una sala **sin medir nada**, con una cámara (idealmente con PTZ), luz estructurada (gray code), MoGe-2 para la geometría y blend automático. TouchDesigner 2025.

El resultado es un lienzo de paredes en metros: las paredes verticales que reciben proyección, desenrolladas de izquierda a derecha y unidas por sus esquinas. El contenido se coloca en ese lienzo y cada proyector lo dibuja recto sobre cada pared.

## Archivos

- `automap.tox`: el componente.
- `comfyui/td_automap_moge.py`: nodo para ComfyUI (va en `ComfyUI/custom_nodes/`). Devuelve la profundidad de MoGe por la API, así que ComfyUI puede estar en otro PC.
- La cámara Tapo con PTZ está en `network/tapo_webcam_setup.tox` (sin credenciales: rellenar IP, usuario y contraseñas en cada sitio).

## Requisitos

**Para calibrar:**
- TouchDesigner 2025 con `numpy` y `cv2` importables desde su Python.
- ComfyUI con GPU NVIDIA, el modelo `models/geometry_estimation/moge_2_vitl_normal_fp16.safetensors` y `td_automap_moge.py` en `custom_nodes`.
- Una cámara (ver abajo).

**Para el show:** solo TouchDesigner, `automap.tox` y la carpeta de calibración. La cámara y ComfyUI no hacen falta.

## Uso

Cada parámetro tiene su ayuda: **Alt + ratón** encima. Dentro del componente hay un DAT `README` con estos mismos pasos.


1. Arrastra `automap.tox` (y la cámara) al proyecto. Ninguna ruta es absoluta: funciona en cualquier PC y en cualquier carpeta.
2. Página **Calibrate**:
   - **Camera**: un TOP (Video Device In, NDI In, cualquier cámara: se usa una sola posición, que debe ver toda la proyección) o un COMP con `out1`. Si el COMP tiene `tapo_ptz`, se mueve por las poses de la tabla `poses` (name, pan, tilt). Por defecto apunta a la hermana `tapo_webcam_setup`.
   - **Cam Focal**: focal en px a la resolución de la imagen de la cámara. 0 = automática: la del `lens_undistort` de la cámara si lo tiene; si no, la estima MoGe. Si la cámara deforma mucho (gran angular), corrige la lente antes de pasarle la imagen.
   - **ComfyUI URL**, **Cal Folder** (por defecto `automap_cal` junto al proyecto) y **Blend Width**.
3. Tabla `salidas`: monitor **por nombre** (por ejemplo `\\.\DISPLAY2`) y resolución. `Open Win` abre la salida.
4. **Calibrate**. Con la sala a oscuras, unos 3-4 minutos por pose. Al acabar, `Status` dice OK o REVISAR con el motivo, y se aplica solo.
5. **Wall Grid** activa la rejilla de verificación: damero, celdas numeradas, esquinas, círculo y diagonales por pared, regla en metros. Todos los proyectores pintan las mismas etiquetas en el mismo sitio: si el solape encaja, se superponen limpias.
6. **Contenido** + **Wall Rect** (X0 Y0 X1 Y1 en metros del lienzo de paredes) colocan el contenido.

Otros botones: **Recompute** (recalcula la última captura sin volver a capturar), **Rebuild Blend** y **Load Cal**.

## Cómo funciona

1. Para cada proyector y cada pose: mueve la cámara, comprueba que el stream está vivo, proyecta el gray code (11+11 bits con inverso), lo captura y lo decodifica en un mapa proyector → cámara.
2. Manda una foto por pose a MoGe-2 (en un hilo, sin bloquear TD) y busca los planos de pared en su nube 3D.
3. Paredes comunes a todos los proyectores: planos verticales que reciben luz, emparejados entre poses (con el giro entre poses sacado del gray code), y una homografía proyector → pared en metros por pared.
4. Blend por distancia al borde de la huella de cada proyector, normalizado entre proyectores en coordenadas de pared.
5. Cada calibración se guarda en `Cal Folder/AAAAMMDD_HHMMSS/` con `report.json` y `log.txt`. `current.json` indica la activa.

## Precauciones

- **Que la imagen de la cámara no esté en espejo.** Si lo está, todo el mapeo sale en espejo en la pared.
- La escala en metros es aproximada (±10 %, la da MoGe). Ángulos y proporciones son correctos.
- MoGe puede variar entre fotos. Si una calibración sale REVISAR, repetirla suele bastar.
- Las superficies horizontales (suelo, techo, muebles) no cuentan como pared.

## Pendiente

- Contenido: muestrear con el aspecto correcto, modos panorama, por pared y mixto, vista de edición y plantilla PNG para producción.
- Stoner detrás del warp para retocar a mano.
- Varios proyectores por salida (composición de salidas).
- Poses automáticas.
