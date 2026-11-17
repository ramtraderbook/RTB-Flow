# Exploración clásica experimental en la web

En `/generator`, la pestaña LLM conserva **Milestone** por defecto. Para explorar en el carril clásico, seleccioná explícitamente **Exploración clásica experimental** y activá solo las opciones deseadas; todas comienzan apagadas. El planificador usa `separate` únicamente cuando se selecciona.

El clásico usa `/llm/runs` y no adquiere la identidad ni los gates del milestone. Sus resultados de Cribado no son aprobación financiera: los finalistas requieren Replay Nautilus fresco y los gates correspondientes. Un fallo de preflight bloquea el lanzamiento, sin fallback. El preflight existente también exige configuración milestone aun para el clásico.

Las funciones son experimentales y deben evaluarse en pruebas controladas; `unified_cli_v1` no se ofrece como opción funcional. Los controles del run iniciado usan su tipo, no la selección del formulario. El historial consulta el registro milestone para distinguirlo del clásico; si la consulta falla no adivina el tipo. Durante un run activo no permite cambiar la selección histórica.
