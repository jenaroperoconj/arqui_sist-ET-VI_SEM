# Dataset de demostración de ShopFast

Catálogo e interacciones **sintéticos**, generados con `python -m training.generate_demo` (semilla 1102). Los nombres y precios se eligieron con fines docentes. Las cifras de impacto empresarial y el dimensionamiento del caso original se evalúan por separado.

- `catalog.csv` registra identificador, nombre, categoría, precio de ejemplo en CLP y disponibilidad. El producto p032 está agotado.
- `events.csv` contiene eventos ordenados en UTC. Las valoraciones explícitas van de 1 a 5. Las compras históricas alimentan la referencia de popularidad. Cada compra del período de evaluación conserva un artículo de contexto anterior a la selección.
- Los clientes u001–u072 tienen historial de entrenamiento. Los clientes u073–u080 permiten medir el comportamiento de arranque en frío.
- La generación simula preferencias de categoría y ruido aleatorio. Las métricas describen este experimento sintético y requieren otra evaluación antes de extrapolarlas a una tienda.
