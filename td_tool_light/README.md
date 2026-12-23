# td_tool_light

Servidor MCP para que Claude Code trabaje en TouchDesigner, en este PC o en otro. Es un solo `.tox`: no necesita LOPs, `uv` ni Python aparte. Probado en Windows con TouchDesigner 2025.32460.

## Herramientas

- `td_code`: ejecuta Python en TouchDesigner. Los cambios en la red se deshacen con Ctrl+Z.
- `capture`: imagen de un operador, una ventana o el escritorio.
- `computers`: lista los PC de Tailscale y cuáles tienen `td_tool_light` listo.

`td_code` y `capture` aceptan `pc`, el nombre o la IP del PC donde trabajar. Sin `pc`, trabajan en el que tienes delante.

## Instalar en un PC

1. Pon `td_tool_light.tox` en tu proyecto. Arranca solo.
2. Escribe tu contraseña en `Password` y pulsa Enter. Con la misma en todos, tus PC entran unos en otros. Puede ser una sola palabra, de 4 letras o más; mejor una que nadie de tu entorno adivine. Da igual poner mayúsculas, tildes o espacios.
3. Si en ese PC vas a usar Claude Code, pulsa `Copy Local Command`, pégalo en una terminal y abre una sesión nueva.
4. Guarda el proyecto.

## Quién puede entrar

- Entre PC hace falta la contraseña. **Quien la sabe controla todos los PC que la usan**: el código se ejecuta con los permisos de TouchDesigner.
- La contraseña no se guarda en ningún sitio: apúntala. El PC guarda una clave derivada de ella en `%LOCALAPPDATA%\td_tool_light`, fuera del proyecto. Para cambiarla, escribe la nueva en cada PC; Claude Code sigue conectado.
- Tras 10 intentos fallidos desde un PC, se le bloquea 10 minutos.
- `Copy Local Command` y `Copy Remote Command` dan acceso solo a ese PC. No los compartas con quien no deba entrar.
- `Tailscale`: acepta equipos de tu red de Tailscale.
- `Local Network`: acepta también equipos de la misma wifi o cable. Viene apagado, porque esa red no cifra lo que se envía.
- `Live Text` muestra en el componente el código que se ejecuta. Apágalo si compartes pantalla.

## Cambiar el código

El código está en `src`. `src/build.py` construye el componente desde TouchDesigner. Con él en marcha, `python tests/test_server.py` lo comprueba.
