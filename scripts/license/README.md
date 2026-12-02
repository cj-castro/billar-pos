# Herramienta de licencias (billar-license)

Corre solo en tu Mac. Crea la llave, guarda bares y pagos, emite códigos de licencia
y publica la licencia de cada bar como una imagen mínima que su actualizador descarga.

La forma principal de usarla es la página local: bar nuevo, pago mensual, reenviar código,
reinstalación y respaldo. Corre en Docker (Docker Desktop en tu Mac). Los comandos siguen
funcionando como alternativa y usan los mismos datos.

Los comandos de Docker llevan la ruta completa de `docker-compose.yml`: se pueden ejecutar desde cualquier carpeta.

## Instalar (con Docker)
1. Crea un token clásico en GitHub (Settings, Developer settings, Personal access tokens,
   Tokens (classic)) con los permisos `repo` y `write:packages`. GitHub pide elegir una caducidad.
   Con una corta (por ejemplo 90 días) un token filtrado dura poco, pero tienes que hacer uno nuevo cada vez;
   con "No expiration" nunca falla, pero un token filtrado sirve para siempre. Elijas lo que elijas, pon un
   recordatorio en tu calendario una semana antes. Al caducar, publicar y respaldar dejan de funcionar
   y la página muestra un aviso rojo.
2. Guárdalo en un archivo, sin dejarlo en el historial del terminal (pega el token, no se ve, Enter):
```
mkdir -p ~/.billar-license && chmod 700 ~/.billar-license
read -rs TOKEN; (umask 077; printf '%s' "$TOKEN" > ~/.billar-license/github-token); unset TOKEN
chmod 600 ~/.billar-license/github-token
```
3. Clona tus datos por HTTPS (usuario `cj-castro`, contraseña: el token):
```
git clone https://github.com/cj-castro/billar-licenses.git ~/billar-licenses
```
4. Construye la imagen: `docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml build`.

El contenedor lee el token del archivo cuando lo necesita: entra a ghcr.io (solo dentro del
contenedor) y se lo da a git para github.com. Nunca lo imprime y la imagen no lo contiene.

Para cambiar el token (por ejemplo, al caducar), repite la línea `read -rs` y reinicia la página,
porque el login a ghcr.io solo se hace al arrancar el contenedor:
```
docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml down
docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml up -d
```
Si `~/.billar-license/github-token` falta o está vacío, todas las pantallas muestran el aviso rojo
"Sin token de GitHub: no se puede publicar ni respaldar". Guarda el token y reinicia la página.
Publicar usa el Docker de tu Mac por `/var/run/docker.sock`.

## Usar la página (Docker)
```
docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml up -d --build     # arrancar
docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml logs              # ver mensajes
docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml down              # detener
```
Abre `http://127.0.0.1:8765/`. El puerto solo se publica en `127.0.0.1`: únicamente tu Mac entra.

Los comandos, con la misma llave y los mismos datos:
```
docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml run --rm licencias billar-license list
docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml run --rm licencias billar-license paid elcometa --method transfer
```
En el resto de esta guía, `billar-license ...` significa
`docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml run --rm licencias billar-license ...` si usas Docker.

### Modo de prueba
Datos, llave y publicación desechables (no toca tus datos, tu token ni ghcr.io):
```
LICENSE_TEST_DIR=/tmp/licencias-prueba docker compose -p licencias-prueba -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.test.yml up --build
```
El modo de prueba tiene su propio nombre de proyecto (`licencias-prueba`): no reemplaza la página real si está corriendo. Los dos usan el puerto 8765, así que detén primero la página real (`docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml down`). Abre `http://127.0.0.1:8765/`. Ctrl+C lo detiene; borra `/tmp/licencias-prueba` al terminar.
Los códigos de prueba no sirven en el POS real (la llave es de prueba).

## Sin Docker
El entorno virtual es obligatorio (la página usa Flask).
```
git clone https://github.com/cj-castro/billar-licenses.git ~/billar-licenses
python3 -m venv ~/.billar-license-venv && ~/.billar-license-venv/bin/pip install -r /Users/cjcastro/devops/billar-pos/scripts/license/requirements.txt
alias billar-license='~/.billar-license-venv/bin/python /Users/cjcastro/devops/billar-pos/scripts/license/billar-license'
billar-license web
```
Pon el `alias` en `~/.zshrc`. Para publicar necesitas Docker con tu sesión iniciada en ghcr.io
(`docker login ghcr.io -u cj-castro`, con un token con permiso `write:packages`).
`billar-license web` abre `http://127.0.0.1:8765/`; opciones: `--port 8800` para otro puerto,
`--no-browser` para no abrir el navegador. Ctrl+C la detiene.

## 1. La llave (una sola vez)
Con Docker, la llave ya existe en `~/.billar-license/private.pem` y el contenedor nunca la crea
(esa carpeta va de solo lectura). Para crear una llave nueva se usa el modo "Sin Docker":
`billar-license keygen`. Si cambias de llave, después de poner la llave pública nueva en
`license_key.py` reconstruye la imagen (`docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml up -d --build`).
`keygen` imprime la llave pública (44 caracteres): se pega en el backend. La llave privada queda en
`~/.billar-license/private.pem` (permisos 600). **Guarda una copia fuera de la Mac**
(USB o gestor de contraseñas). Sin ella no puedes emitir licencias. Nunca va al repositorio.

Cada código nuevo se comprueba contra la llave pública del sistema
(`backend/app/services/license_key.py`). Si tu llave privada no coincide, la herramienta se
niega a emitir el código (un pago ya registrado queda guardado). Si el sistema no tiene llave
pública (el archivo falta o `PUBLIC_KEYS` está vacío), también se niega: no emite ningún código,
porque el sistema lo rechazaría. Primero pon tu llave pública en `license_key.py`.

## 2. Datos y respaldo
Los datos viven en `~/billar-licenses/licenses.db`, dentro de un repositorio PRIVADO:
(Ya lo clonaste en la instalación.) Junto a la base se escribe `registry-export.json`, una copia legible que se actualiza tras cada
cambio (la herramienta nunca la lee). El archivo viejo `registry.json` ya no se usa: si existe y
todavía no hay `licenses.db`, se importa una sola vez y se renombra `registry.json.imported`.
Nunca guardes la llave privada en esa carpeta.

Para respaldar, pulsa **Respaldar** en la página: hace el commit y el push de `licenses.db` y
`registry-export.json`. La página avisa "Cambios sin respaldar" cuando hay algo sin guardar o
sin subir, y avisa en rojo si la carpeta no es un repositorio git.

## 3. Abrir la página
Con Docker: `docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml up -d --build` y abre `http://127.0.0.1:8765/`. Sin Docker:
`billar-license web`. Solo funciona desde esta Mac.

Qué hace cada pantalla:
- **Licencias**: lista de bares con "Pagado hasta", estado y último pago. "+ Nuevo bar" agrega
  uno. "Ver archivados" muestra los bares archivados.
- **Bar**: datos (contacto, teléfono, install ID, notas), pagos y códigos emitidos.
  "Registrar pago", "Reenviar código" y "Editar datos" arriba; "Cambiar install ID" y
  "Archivar" dentro de "Más opciones", al final de la página ("Reactivar" en un bar archivado).
- **Planes**: lista de planes (nombre, meses, precio). "+ Nuevo plan", "Editar", "Desactivar" (y "Activar"; "Ver desactivados").
- **Registrar pago**: plan y cantidad (el monto se llena con el precio, y puedes cambiarlo, por ejemplo un descuento; "Meses" es solo para un pago sin plan), método y nota. "Registrar pago y
  emitir código" guarda el pago, firma el código, lo publica y abre la pantalla del código.
- **Código**: "Copiar código", "Enviar por WhatsApp" (con el teléfono del bar) y "Publicar".

Notas:
- Si el pago se guardó pero no se pudo firmar el código, el bar muestra "pago sin código".
  Corrige el problema y pulsa **Emitir código**.
- **Reenviar código** firma un código nuevo (misma fecha, sin pago nuevo).
- Solo el código más reciente se puede publicar; uno viejo pisaría la imagen del bar con una
  fecha menor. Los códigos viejos tampoco tienen botón de WhatsApp.
- Un bar archivado no recibe pagos hasta que lo reactivas.

## 4. Agregar un bar
El install id sale de Configuración > Licencia en el POS del bar. El id del bar es corto, en
minúsculas, números, guion o guion bajo (por ejemplo `elcometa`); `nuevo` está reservado.
En la página: "+ Nuevo bar". Con comandos (`--plan` necesita un plan que ya exista, ver la sección 5):
```
billar-license bar add bola8 --name "Bola 8" --install-id <uuid> --perpetual
billar-license bar add elcometa --name "El Cometa" --install-id <uuid> --contact "Ana" --phone 5551234567 --plan Mensual
```

## 5. Planes y pagos
Un plan es un nombre, unos meses y un precio (por ejemplo "Mensual", 1 mes, $1,500). Crea los planes
primero. En la página: **Planes** (barra de arriba) > "+ Nuevo plan" (nombre de hasta 40 caracteres,
meses de 1 a 36, precio). "Editar" cambia un plan sin tocar los pagos ya registrados. "Desactivar" lo
oculta para bares nuevos; un plan usado nunca se borra. El plan de un bar se elige en "Plan" al crear
el bar o en "Editar datos". El nombre del plan va dentro del código; un bar sin plan o sin vencimiento
lleva `standard`.

Para cobrar: el bar > "Registrar pago". Elige plan y "Cantidad": meses = meses del plan x cantidad
(máximo 36) y el monto se llena con precio x cantidad (puedes escribir otro, por ejemplo un descuento).

Con comandos:
```
billar-license plan add Mensual --months 1 --price 1500
billar-license plan add Anual --months 12 --price 12000
billar-license plan list
billar-license paid elcometa --method transfer --note "SPEI 4821"          # usa el plan del bar
billar-license paid elcometa --plan Anual --quantity 2 --method transfer
billar-license paid elcometa --plan Anual --method cash --amount 11000     # descuento
billar-license paid elcometa --months 3 --method cash                      # sin plan
```
Métodos: transfer, cash, card, oxxo. `--amount` reemplaza el monto del precio. `--months` es solo para
un pago sin plan: no lo combines con `--plan` ni `--quantity` (la herramienta lo rechaza porque
registraría un monto equivocado); un pago con `--months` no guarda monto si no das `--amount`.
`paid` calcula la nueva fecha (si paga antes, suma desde el vencimiento actual), guarda el pago,
emite la licencia, la publica y muestra el código y la línea "Monto:". Usa `--no-publish` para no
publicar. Si Docker falla, el código sale igual y puedes pegarlo; publica después con
`billar-license publish <bar>`.

## 6. Reinstalación (nuevo install id)
En la página: el bar > "Más opciones" > "Cambiar install ID" > "Cambiar", y luego "Reenviar código". Con comandos:
```
billar-license bar set-install elcometa <uuid-nuevo>
billar-license issue elcometa
```

## 7. Ver el estado
```
billar-license list
```

## Qué enviar al cliente
Por WhatsApp, el código completo (la línea que empieza con `BPL1.`) y la fecha "Pagado hasta".
En la página, el botón "Enviar por WhatsApp" arma el mensaje. El cliente lo pega en
Configuración > Licencia. Si el bar ya tiene el actualizador, la licencia también le llega sola
a las 03:00.

## Pruebas
```
~/.billar-license-venv/bin/python scripts/license/test_billar_license.py
~/.billar-license-venv/bin/python scripts/license/test_licadmin_service.py
~/.billar-license-venv/bin/python scripts/license/test_licadmin_web.py
```
