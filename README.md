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

La entrega en AVA incluye los dos PDF y el enlace al repositorio. La demostración se realiza en el computador del equipo.

| Material | Archivo |
|---|---|
| Informe técnico, 10 páginas | [PDF](docs/EP3_Equipo_Aguilera_Marin_Castillo.pdf) · [Word editable](docs/Informe_tecnico_EP3_ShopFast.docx) |
| Presentación y guion para la defensa, 6 diapositivas | [PDF](docs/EP3_Presentacion_Equipo_Aguilera_Marin_Castillo.pdf) · [PowerPoint con notas](docs/EP3_Presentacion_Equipo_Aguilera_Marin_Castillo.pptx) |

Las [36 pruebas automatizadas](evidence/pruebas-locales.txt) pasaron. La [verificación HTTP con SQLite](evidence/verificacion_http_local.json) pasó nueve comprobaciones. En la prueba de duplicados, la API respondió 202 a ambos envíos del mismo clic y el consumidor guardó una sola fila. La cola terminó vacía. Las capturas de Chrome muestran la [portada personalizada](evidence/capturas/01-personalizado-http.png), la [ficha con el clic aceptado](evidence/capturas/02-ficha-clic-http.png) y el [ranking por popularidad de un cliente nuevo](evidence/capturas/03-popularidad-http.png).

Con la demo Python abierta, se puede repetir la verificación así.

```powershell
python scripts/verificar_local.py --sqlite var/events.sqlite3 --output evidence/verificacion_http_local.json
```

Para probar el despliegue completo, abrir Docker Desktop, liberar los puertos de la demo Python y ejecutar desde la raíz del repositorio.

```powershell
python scripts/validar_entrega.py
```

El comando verifica HTTPS y el recorrido de un clic por RabbitMQ hasta MySQL. Genera `evidence/verificacion_http_compose.json` y `evidence/estado_compose.txt`. Después ejecuta Locust durante un minuto de calentamiento y diez minutos de medición. El directorio `evidence/locust-compose/` guarda los percentiles, el throughput, los errores y el consumo de CPU y memoria. Para repetir únicamente la integración, usar `--solo-integracion`.

### Resultados de Docker Compose

La [verificación con Compose](evidence/verificacion_http_compose.json) aprobó nueve comprobaciones, con HTTPS para la API y HTTP para el modelo. Dos envíos del mismo clic recibieron HTTP 202 y el consumidor dejó una sola fila en MySQL. El [estado de Compose](evidence/estado_compose.txt) registra los servicios y las respuestas de la API.

Locust 2.31.8 midió 11.889 rankings por HTTP en 599,9 s con Docker Engine 28.5.2 y Compose 2.40.3 en Ubuntu 24.04 sobre WSL2. El p95 fue de 14,62 ms, con 0 errores (0,00 %) y un caudal de 19,817 rankings/s. El caudal quedó por debajo de 20 solicitudes/s. Los umbrales de latencia y error se cumplieron en ambos contextos. Las cifras por ruta y servicio están en el [resumen de Locust](evidence/locust-compose/resumen.json) y el [CSV de recursos](evidence/locust-compose/recursos.csv). El caudal usa el total de rankings al cierre y la duración monotónica. Los CSV de Locust guardan cortes periódicos y su agregado incluye las sesiones.

El [ensayo de la demo en Edge](evidence/ensayo_demo_compose.json) verificó los dos rankings personalizados, el Top 5 de la ficha, el clic persistido en MySQL y el respaldo por popularidad para un cliente nuevo.
