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

## Resultados verificados en Docker Compose

La integración con servicios reales aprobó las nueve comprobaciones,
incluyendo HTTPS y el recorrido API → RabbitMQ → consumidor → MySQL.
Al enviar dos veces el mismo evento, se confirmó una sola fila en MySQL.

La prueba de carga con Locust utilizó 60 segundos de calentamiento
y aproximadamente 600 segundos de medición con veinte usuarios virtuales.

| Indicador | Resultado |
|---|---:|
| Solicitudes | 12.000 |
| Throughput | 20,002 solicitudes/s |
| Latencia p50 | 34,49 ms |
| Latencia p95 | 47,25 ms |
| Latencia p99 | 51,32 ms |
| Errores | 0 % |

La carga midió recomendaciones por HTTP. La integración se verificó
por HTTPS. Los resultados corresponden al entorno local y a datos sintéticos.

Evidencias:
- [Integración](evidence/verificacion_http_compose.json)
- [Estado de servicios](evidence/estado_compose.txt)
- [Resultados de Locust](evidence/locust-compose/resumen.json)
- [Consumo de recursos](evidence/locust-compose/recursos.csv)
