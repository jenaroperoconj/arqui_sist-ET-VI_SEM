# ShopFast · Recomendaciones de productos

Demostración local de la EP3 de Arquitectura de Sistemas de Inteligencia Artificial. La tienda muestra diez sugerencias en portada y cinco en la ficha de un producto. El ranking se calcula con un modelo de factorización matricial entrenado con valoraciones. Los clientes nuevos reciben productos populares. Todos los datos de la demostración son sintéticos.

## Iniciar en el computador

Desde la raíz del repositorio, con Python 3.12:

```powershell
python run_local.py
```

Abrir [el dashboard](http://127.0.0.1:8000/). El comando inicia tres procesos: el servicio de inferencia, la API y el consumidor de interacciones. La cola y el historial del demo usan SQLite en `var/events.sqlite3`. Se incluye el modelo entrenado. Ctrl+C detiene los tres procesos. Si los puertos ya están ocupados, se pueden elegir otros con `python run_local.py --port 8100 --model-port 8180`.

1. Seleccionar **Cliente 1** y revisar el Top 10, el origen y la versión. Cambiar a **Cliente 2** para comparar el orden.
2. Abrir un producto. La ficha muestra hasta cinco sugerencias y excluye el producto consultado. El clic se envía por la API y el consumidor lo guarda una sola vez por identificador.
3. Elegir **Cliente nuevo** para ver el respaldo de más vendidos. La interfaz indica el origen del ranking.
4. Abrir [el estado del modelo](http://127.0.0.1:8080/ping), [la disponibilidad de la API](http://127.0.0.1:8000/ready) y [el contrato OpenAPI](http://127.0.0.1:8000/openapi.json).

El modo de demostración emite JWT breves para tres perfiles fijos. Los puntajes expresan afinidad del modelo. La conversión y el ticket promedio son objetivos del caso de negocio.

## Integración con RabbitMQ y MySQL

Con Docker Compose y Docker Engine en funcionamiento, detener primero el demo Python para liberar los puertos e iniciar el conjunto destinado a la entrega:

```powershell
python deploy/init_env.py
docker compose up --build -d
docker compose ps
```

La API consulta el modelo por HTTP interno y publica cada interacción con confirmación del broker RabbitMQ. Un worker independiente confirma la entrega después de escribir el evento en MySQL. La clave única `event_id` permite procesar reentregas. Para observar la ejecución:

```powershell
docker compose logs --tail 50 api worker model
docker compose cp web:/trust/ca.pem shopfast-local-ca.pem
curl.exe --cacert shopfast-local-ca.pem https://localhost:8443/ready
```

El proxy sirve [el dashboard local](http://localhost:8000/) y [HTTPS con la CA del proyecto](https://localhost:8443/). La descarga inicial de imágenes y dependencias requiere Internet. `docker compose stop` detiene los servicios y conserva sus volúmenes.

## Modelo y evidencia

| Elemento | Implementación |
|---|---|
| Datos | 32 productos y 1.584 valoraciones de entrenamiento. Ocho perfiles adicionales permiten evaluar el arranque en frío. |
| Algoritmo | Factorización matricial con sesgos, entrenada mediante descenso de gradiente estocástico en Python. 50 factores, 20 épocas, semilla 1102. |
| Evaluación | Separación temporal entre entrenamiento, validación y prueba. La referencia de popularidad usa compras anteriores al corte. |
| Resultados en prueba | F1 de 0,290 en Top 10 y 0,368 en Top 5. Popularidad obtuvo 0,102 y 0,068 respectivamente. Resultados limitados a datos sintéticos. |

```powershell
python -m training.generate_demo
python -m training.train
python -m unittest discover -s tests -v
```

Los CSV y la descripción del dataset están en [data](data/README.md). [La evaluación](artifacts/evaluation.json) desglosa las métricas por contexto y por historial. [La medición de carga local](evidence/local-load.json) registró 1.200 consultas en proceso, 20 por segundo y cero errores. La latencia p95 fue de 1,241 ms. [El protocolo de rendimiento](performance/README.md) incluye el escenario Locust por HTTP de diez minutos.

## Verificación para la entrega

La pauta pide entregar el código y el informe de diez páginas, adjuntar capturas y demostrar el sistema funcionando durante la defensa. El equipo indicó que el docente autorizó la ejecución local. [El informe](docs/Informe_tecnico_EP3_ShopFast.docx) distingue los resultados medidos de la validación que falta en el computador de la demostración.

Las capturas de [un cliente con historial](evidence/capturas/01-dashboard-personalizado-wsgi.png) y [un cliente nuevo](evidence/capturas/02-dashboard-cliente-nuevo-wsgi.png) muestran Chrome renderizando respuestas reales del modelo sintético. En esta prueba de interfaz, el navegador entregó las solicitudes directamente a la aplicación WSGI mediante un adaptador de pruebas, sin una conexión TCP entre los servicios.

La suite cubre autenticación, autorización, límites de solicitudes, rankings, respaldo por popularidad, confirmación de eventos y persistencia idempotente. El resultado de la sesión de desarrollo está en [el registro de pruebas](evidence/pruebas-locales.txt). Los dos ensayos que necesitan TCP de loopback se omiten solamente si el sistema restringe esa conexión. En esta sesión se comprobó el manifiesto Compose y los certificados locales. Quedan por verificar la ejecución del conjunto RabbitMQ/MySQL y la prueba de carga Locust por red en el equipo de la defensa.

Con el demo Python abierto, este comando consulta ambos servicios por HTTP, registra dos veces un clic y verifica que SQLite conserve una sola fila. Genera el informe sin guardar credenciales.

```powershell
python scripts/verificar_local.py --sqlite var/events.sqlite3 --output evidence/verificacion_http_local.json
```

Para Compose, ejecutar `python scripts/verificar_local.py --compose --output evidence/verificacion_http_compose.json`. En ese modo el verificador comprueba la aceptación de los eventos por la API y busca en MySQL la única fila correspondiente al clic duplicado.
