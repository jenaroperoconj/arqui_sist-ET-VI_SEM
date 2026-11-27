# Pruebas de carga de ShopFast

## Escenario Locust de la EP3

Dos ejecuciones seguidas separan el calentamiento de las muestras evaluadas. Cada usuario virtual solicita un ranking por segundo y alterna entre portada y ficha de `p001`. Con sesiones de demostración se distribuyen los perfiles en ciclos de cuatro: `u001`, `u002`, `u001` y `new-user`. La carga efectiva depende del tiempo de respuesta. Evaluar el throughput observado y las filas `ranking/home` y `ranking/product` del CSV. Las filas `preparacion/sesion` corresponden al inicio de sesión y quedan fuera de la medición de rankings.

En una terminal PowerShell desde la raíz, iniciar el modelo entrenado y la API según el README del proyecto. Para la instancia local de prueba, establecer `$env:SHOPFAST_RATE_LIMIT='2400'` y `$env:SHOPFAST_DEMO_ENABLED='1'` antes de iniciar la API. La cuota de prueba evita que los pocos perfiles compartidos agoten su límite por minuto. El comportamiento HTTP 429 se comprueba por separado en las pruebas funcionales.

En una segunda terminal:

```powershell
python -m pip install locust==2.31.8
python -m locust -f performance/locustfile.py --headless --host http://127.0.0.1:8000 -u 5 -r 5 -t 60s --only-summary
python -m locust -f performance/locustfile.py --headless --host http://127.0.0.1:8000 -u 20 -r 20 -t 10m --csv evidence/locust --csv-full-history --only-summary
```

Con la demo deshabilitada, pasar un JWT válido mediante `SHOPFAST_LOAD_TOKEN` e indicar su usuario en `SHOPFAST_LOAD_USER`. El escenario acepta un destino loopback. El umbral del caso es p95 inferior a 500 ms y menos de 1 % de errores a 20 solicitudes/s durante diez minutos.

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
