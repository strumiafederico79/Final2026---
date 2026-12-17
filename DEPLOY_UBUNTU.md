# Lanzar LGMDM Studio en Ubuntu desde cero

Guía para instalar y arrancar el proyecto `strumiafederico79/Final2026---` en una máquina Ubuntu limpia. Los comandos asumen **Ubuntu Server 24.04 LTS**, acceso SSH con un usuario con permisos `sudo` y conexión a Internet.

> **Importante:** estos pasos levantan el frontend de Vite en modo desarrollo, accesible desde la red para probar la aplicación. No es una configuración de producción: no incluye dominio, HTTPS, proxy inverso ni servicios systemd. No expongas esta configuración directamente a Internet como despliegue permanente.

## 1. Actualizar Ubuntu

Conéctate al servidor por SSH y actualiza los paquetes:

```bash
sudo apt update
sudo apt full-upgrade -y
```

Si la actualización instaló un kernel nuevo, reinicia y vuelve a conectarte por SSH:

```bash
sudo reboot
```

Después de volver a entrar, comprueba la versión de Ubuntu:

```bash
lsb_release -a
```

## 2. Instalar herramientas y dependencias del sistema

El backend procesa audio y necesita bibliotecas del sistema, incluido FFmpeg. El frontend requiere Node.js y npm:

```bash
sudo apt update
sudo apt install -y git curl ca-certificates build-essential python3 python3-venv python3-dev python3-pip ffmpeg libsndfile1 libsndfile1-dev nodejs npm
```

Comprueba que las herramientas estén instaladas:

```bash
git --version
python3 --version
node --version
npm --version
ffmpeg -version
```

El proyecto admite dependencias de audio y modelos de IA grandes. La instalación de Python puede tardar y ocupar varios gigabytes, especialmente por PyTorch y los modelos de separación de audio.

## 3. Descargar el repositorio

Clona el repositorio en el directorio personal del usuario actual:

```bash
cd "$HOME"
git clone https://github.com/strumiafederico79/Final2026---.git
cd "$HOME/Final2026---"
```

Confirma que estás en la raíz correcta y que existen los directorios principales:

```bash
pwd
ls -la
```

## 4. Configurar el backend

Crea un entorno virtual Python para no instalar dependencias en el sistema:

```bash
cd "$HOME/Final2026---/backend"
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip setuptools wheel
```

Instala todas las dependencias indicadas por el proyecto:

```bash
python -m pip install -r requirements.txt
```

Para desarrollo (tests y checks de calidad) instala también las dependencias de
`requirements-dev`:

```bash
python -m pip install -r requirements-dev.txt
```

Verifica que todo esté sano antes de seguir (mismos checks que corre el CI en
cada push):

```bash
./lint.sh          # ruff (estilo) + mypy (tipos) + pytest
# o por separado:
python -m ruff check .
python -m pytest tests/ -q
```

Crea un archivo `.env` con secretos nuevos y la dirección que usará el navegador. El comando pide el correo y la contraseña de administrador sin mostrar la contraseña mientras la escribes:

```bash
SERVER_IP="$(hostname -I | awk '{print $1}')"
read -r -p "Correo del administrador: " ADMIN_EMAIL
read -r -s -p "Contraseña del administrador (mínimo 8 caracteres): " ADMIN_PASSWORD
echo
JWT_SECRET="$(openssl rand -hex 32)"
cat > .env <<EOF
JWT_SECRET=${JWT_SECRET}
ADMIN_EMAIL=${ADMIN_EMAIL}
ADMIN_PASSWORD=${ADMIN_PASSWORD}
FRONTEND_ORIGIN=http://${SERVER_IP}:5173
CORS_ORIGINS=http://${SERVER_IP}:5173
EOF
chmod 600 .env
unset ADMIN_PASSWORD JWT_SECRET ADMIN_EMAIL
```

Muestra la IP detectada para poder usarla luego desde tu ordenador:

```bash
echo "IP del servidor: ${SERVER_IP}"
```

Si el servidor tiene varias interfaces de red o una IP pública distinta de la IP mostrada, edita `backend/.env` y sustituye la IP de `FRONTEND_ORIGIN` y `CORS_ORIGINS` por la dirección con la que accederás al sitio:

```bash
nano .env
```

Guarda en nano con `Ctrl+O`, `Enter` y sal con `Ctrl+X`. No compartas el archivo `.env`: contiene la contraseña y la clave JWT.

## 5. Preparar el frontend

Abre una segunda sesión SSH o deja esta sesión preparada para iniciar primero el backend. En una nueva sesión, ejecuta:

```bash
cd "$HOME/Final2026---/frontend"
npm ci
```

Opcionalmente, valida que el frontend compile correctamente para producción:

```bash
npm run build
```

El comando de build genera los archivos estáticos en `frontend/dist`. Para los pasos de esta guía se usará el servidor de desarrollo de Vite, no ese directorio.

## 6. Abrir el puerto del frontend en el firewall

El backend se mantendrá enlazado a `127.0.0.1:8000`; el navegador llegará al backend a través del proxy de Vite. Por eso solo hace falta permitir el puerto `5173` desde la red.

Si UFW está activo o quieres activarlo, permite SSH antes de activarlo para no perder la conexión remota:

```bash
sudo ufw allow OpenSSH
sudo ufw allow 5173/tcp
sudo ufw enable
sudo ufw status
```

Si tu proveedor tiene un firewall o reglas de red en su panel de control, permite también TCP `5173` allí. No abras el puerto `8000` a Internet.

## 7. Arrancar el backend

En la primera sesión SSH, activa el entorno virtual y arranca FastAPI con Uvicorn:

```bash
cd "$HOME/Final2026---/backend"
source .venv/bin/activate
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Deja esta terminal abierta. En otra sesión SSH, verifica que la API responde:

```bash
curl --fail http://127.0.0.1:8000/health
```

Una respuesta HTTP correcta confirma que el backend arrancó. Si el comando falla, revisa los mensajes de error de la primera terminal y confirma que `backend/.env` tiene `JWT_SECRET` configurado.

## 8. Arrancar el frontend

En la segunda sesión SSH, ejecuta el servidor de desarrollo escuchando en todas las interfaces de red:

```bash
cd "$HOME/Final2026---/frontend"
npm run dev -- --host 0.0.0.0
```

Vite debe indicar que está disponible en el puerto `5173`. Deja también esta terminal abierta.

## 9. Abrir la aplicación

Desde tu navegador, abre la dirección indicada por el comando `echo` del paso 4:

```text
http://IP_DEL_SERVIDOR:5173
```

Por ejemplo, si la IP del servidor fuera `203.0.113.10`, abre `http://203.0.113.10:5173`. Inicia sesión con el correo y la contraseña de administrador que configuraste en el paso 4.

## 10. Detener o volver a arrancar

Para detener cada proceso, vuelve a su terminal y pulsa `Ctrl+C`. Si cierras las terminales, ambos servidores se detendrán.

Para volver a arrancarlos, repite los comandos de los pasos 7 y 8 en dos sesiones SSH. En la sesión del backend:

```bash
cd "$HOME/Final2026---/backend"
source .venv/bin/activate
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

En la sesión del frontend:

```bash
cd "$HOME/Final2026---/frontend"
npm run dev -- --host 0.0.0.0
```
