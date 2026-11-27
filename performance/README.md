# Pruebas de carga de ShopFast

## Escenario Locust de la EP3

Para ejecutar la validación completa, abrir Docker Desktop y ejecutar `python scripts/validar_entrega.py` desde la raíz del proyecto. Esta opción crea un entorno Python para Locust y restaura la cuota de la API al terminar.

Para preparar el entorno manualmente, con los puertos 8000, 8080 y 8443 disponibles, ejecutar estos comandos en PowerShell. La cuota de prueba permite compartir los perfiles entre usuarios virtuales durante la medición.

```powershell
python -m pip install locust==2.31.8
python deploy/init_env.py
$env:SHOPFAST_DEMO_ENABLED='1'
$env:SHOPFAST_RATE_LIMIT='2400'
docker compose up --build -d --wait
```

Ejecutar el calentamiento, la medición y el registro de CPU y memoria con un solo comando.

```powershell
python performance/locust_local.py --compose --output-dir evidence/locust-compose
```

El comando comprueba la API y el modelo locales, calienta durante 60 segundos con cinco usuarios y mide en una segunda ejecución durante diez minutos con veinte usuarios. Cada usuario solicita un ranking por segundo y alterna entre la portada y la ficha de `p001`. Por cada cuatro usuarios virtuales se asignan los perfiles `u001`, `u002`, `u001` y `new-user`. Para usar una sesión propia, indicar `SHOPFAST_LOAD_TOKEN` y `SHOPFAST_LOAD_USER` en el entorno del proceso.

| Archivo generado | Qué revisar |
| --- | --- |
| `resumen.json` | Compara `observed_rps` con los 20 rankings/s propuestos. `measurement` incluye duración real, cantidad de solicitudes, errores y p50/p95/p99 en milisegundos para el total, la portada y la ficha. Los percentiles se calculan sobre las respuestas individuales por rango más cercano. |
| `recursos.csv` | Registra CPU y memoria en MiB por contenedor cada diez segundos durante la medición. `resources` en el resumen indica cantidad, cobertura temporal, fallos de muestreo, promedio y pico por servicio y para los seis contenedores en conjunto. En Docker, 100 % de CPU equivale a un núcleo lógico. |
| `medicion_stats.csv` y `medicion_stats_history.csv` | Contienen las estadísticas y la evolución temporal de Locust. `ranking/home` y `ranking/product` identifican las solicitudes evaluadas. `preparacion/sesion` figura aparte y se excluye del caudal y los percentiles del resumen. |

Los umbrales son p95 inferior a 500 ms y menos de 1 % de errores. `latency_and_error_thresholds_met` evalúa ambos para el total y para cada contexto. El caudal efectivo se informa por separado y depende de las respuestas recibidas. La ejecución devuelve un código de error si falta un contexto, falla un umbral o faltan muestras de recursos. Una nueva ejecución conserva las mediciones anteriores en la carpeta y escribe el nuevo resultado en una subcarpeta fechada.

Para aplicar Locust a los procesos de `run_local.py` en los puertos predeterminados, establecer las mismas variables de cuota y demostración antes de iniciarlos, y ejecutar el comando de carga sin `--compose`, con `--output-dir evidence/locust-python`. Ese modo mide HTTP entre procesos y guarda las métricas de Locust. La medición de recursos requiere el despliegue en Docker Compose.

## Medición HTTP local reproducible

```powershell
python performance/local_benchmark.py --transport http --seconds 60 --out evidence/local-http.json
```

Este comando levanta la API en el puerto 18770 y la inferencia en el 18771, envía solicitudes HTTP, comprueba el ranking y apaga ambos procesos. La latencia incluye la conexión y la lectura del JSON en el cliente. Se excluyen los 10 segundos iniciales de calentamiento a 5 solicitudes/s. La ventana de medición usa 20 solicitudes/s y reporta percentiles de rango más cercano. Para repetir el perfil de diez minutos se puede usar `--seconds 600` y otra ruta de salida.

## Medición disponible sin puertos TCP

```powershell
python performance/local_benchmark.py --transport wsgi --seconds 60 --out evidence/local-load.json
```

Este modo pasa solicitudes WSGI a la aplicación y evalúa el modelo embebido. Cronometra autenticación, filtros, inferencia y serialización en el mismo proceso. `evidence/local-load.json` indica el transporte, la herramienta, la duración, los errores y la versión del modelo. La prueba formal de red con Locust tiene su propio reporte.
