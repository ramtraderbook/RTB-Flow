# LLM Maintenance — RTB-Flow v1.0

Guía operativa para mantener la capa `backend/llm/` al día cuando los providers (Anthropic, OpenCode Zen) actualizan su catálogo de modelos, cambian precios, o cuando se agrega un provider nuevo.

---

## Arquitectura actual

RTB-Flow v1.0 soporta **3 providers LLM** en el generador de estrategias:

| Provider | Auth | API Key env | Modelos | Formato |
|----------|------|-------------|---------|---------|
| **Anthropic** (directo) | `x-api-key` | `ANTHROPIC_API_KEY` | 6 modelos Claude | Anthropic oficial |
| **OpenAI** (directo) | `Bearer` | `OPENAI_API_KEY` | 8 modelos GPT-6 | Responses API (`/responses`) |
| **OpenCode Zen** (gateway) | **por familia**: `x-api-key` (claude `/messages`), `Bearer` (gpt/oss/gemini) | `OPENCODE_ZEN_API_KEY` | ~67 modelos activos en 4 familias (GPT, Claude, Gemini, OSS; incluye Grok/Muse bajo `/responses`) | 4 endpoints según familia |

### Única fuente de verdad

Todos los modelos, precios, context windows y endpoints viven en **un solo archivo**:

```
backend/llm/catalog.yaml
```

Los providers (`anthropic_provider.py`, `opencode_zen_provider.py`), el factory y el cost tracker **leen dinámicamente** de este archivo. **NUNCA hardcodear modelos o precios en código Python.**

### Archivos que lee el sistema al arrancar

```
backend/llm/
├── catalog.yaml          ← EDITAR ESTE cuando cambian modelos/precios
├── catalog.py            ← loader (cache con @lru_cache, NO tocar)
├── anthropic_provider.py ← lee catalog, NO hardcodea
├── opencode_zen_provider.py ← lee catalog, NO hardcodea
├── factory.py            ← lee catalog, NO hardcodea
└── cost_tracker.py       ← lee catalog, NO hardcodea
```

---

## Qué pasa cuando cambian los modelos (comportamiento del sistema)

| Escenario | Qué pasa sin acción | Cómo se detecta |
|-----------|---------------------|-----------------|
| **Provider agrega modelo nuevo** | Sistema no lo conoce; si alguien lo pide, tira `LLMConfigError: Model 'X' not found` | Falla rápido antes del request |
| **Provider remueve modelo** | Primer request real responde `400 model not found` → capturado como `LLMAPIError` | Al ejecutar generate() |
| **Provider cambia precio** | Seguís calculando con precio viejo — no rompe nada, pero reportes desactualizados | Visible al revisar facturas |
| **Provider cambia formato de response** | Parser rompe → `LLMInvalidResponseError` | Al ejecutar generate() (raro) |

**Regla clave:** el sistema **falla rápido y claro**, nunca corrompe datos. Los runs históricos siguen consultables vía modelos marcados `deprecated: true`.

### Cadencia recomendada

- Revisar **una vez al mes**:
  - https://opencode.ai/docs/es/zen (catálogo y pricing de Zen)
  - https://docs.anthropic.com/en/docs/models (catálogo y pricing de Claude directo)
- 5 minutos de revisión evitan sorpresas en la factura.

---

## 📋 PROMPT A — Actualizar catálogo de un provider existente

Usar cuando Anthropic u OpenCode Zen agregan/quitan modelos o cambian precios.

### Cómo usar este prompt

1. Consultar la doc oficial del provider y capturar los cambios
2. Copiar el prompt de abajo
3. Completar las secciones `{...}` con los datos reales
4. Pegar en Claude Code / OpenCode / el agente que uses
5. Validar con el comando del final

---

```
Actualizar el catalogo de modelos LLM en RTB-Flow.

## Archivo a modificar

UNICO archivo: backend/llm/catalog.yaml

NO tocar ningun archivo .py. NO tocar factory.py, cost_tracker.py, ni los providers.
Todo el sistema lee de catalog.yaml dinamicamente.

## Provider afectado

{anthropic | opencode_zen}

## Fuente de los cambios

URL doc oficial: {URL}
Fecha de consulta: {YYYY-MM-DD}

## Cambios a aplicar

### AGREGAR modelos nuevos

Agregar bajo `providers.{provider}.models` las siguientes entradas:

- id: "{nuevo-modelo-id}"
  family: "{claude | gpt | gemini | oss}"
  context_window: {int}
  input_price_per_1m: {float}   # USD
  output_price_per_1m: {float}  # USD
  capabilities: [{"chat", "json_mode", "vision", "tool_use", "code"}]  # las que apliquen
  notes: "{opcional}"

Ejemplo histórico (no es un modelo vigente):
- id: "claude-sonnet-4-7"
  family: "claude"
  context_window: 200000
  input_price_per_1m: 3.00
  output_price_per_1m: 15.00
  capabilities: ["chat", "json_mode", "vision", "tool_use"]
  notes: "Successor to claude-sonnet-4-6"

### MARCAR DEPRECADOS (NO BORRAR)

Para cada modelo que el provider ya no ofrece, agregar `deprecated: true`:

- id: "{modelo-viejo-id}"
  deprecated: true   # comentario: fecha de deprecation, razon

IMPORTANTE: NO eliminar la entrada. Los runs historicos en la DB referencian
estos modelos para calculo retroactivo de costos. El flag deprecated los oculta
de listados activos pero mantiene la informacion de pricing.

### ACTUALIZAR PRECIOS

Si un modelo cambio de precio, editar los valores dejando comentario con fecha:

- id: "{modelo-id}"
  input_price_per_1m: {nuevo}   # updated {YYYY-MM-DD} (was {viejo})
  output_price_per_1m: {nuevo}  # updated {YYYY-MM-DD} (was {viejo})

### CAMBIAR default_model (si aplica)

Solo si el default_model actual del provider esta deprecado o el provider
recomienda otro como nuevo default.

Bajo `providers.{provider}`:
  default_model: "{nuevo-default-id}"

## Reglas duras

1. NO tocar ningun archivo .py - solo catalog.yaml
2. NO borrar modelos existentes - usar deprecated: true
3. NO cambiar el schema del YAML (mantener las keys: id, family, context_window, etc.)
4. Comentarios de fecha en CADA cambio de precio
5. Validar que default_model de cada provider existe y NO esta deprecated
6. Encoding UTF-8 al guardar el archivo
7. Para opencode_zen: family DEBE ser uno de {gpt, claude, gemini, oss} - esto
   determina el endpoint al que se rutea el request
8. context_window en TOKENS (no caracteres)
9. Precios en USD por 1M tokens

## Validacion post-cambio

Correr estos comandos y verificar:

```bash
# 1. El catalog carga sin errores
python -c "from backend.llm.catalog import load_catalog; print(load_catalog())"

# 2. Los modelos nuevos aparecen
python scripts/test_llm_providers.py --list-models --provider {provider}

# 3. Los modelos deprecados NO aparecen en listado activo
# (deben seguir en catalog.yaml pero no aparecer aca)

# 4. El default_model responde a un prompt real (si hay API key)
python scripts/test_llm_providers.py --provider {provider} --prompt "Say ok"

# 5. Un modelo nuevo especifico responde (si hay API key)
python scripts/test_llm_providers.py --provider {provider} --model "{nuevo-modelo-id}" --prompt "Say ok"

# 6. Cost tracking funciona con el modelo nuevo
python -c "from backend.llm.cost_tracker import calculate_cost; print(calculate_cost('{nuevo-modelo-id}', 1000, 500))"
# Debe devolver un float > 0 (o == 0 si es modelo gratuito)
```

## Criterio de exito

- catalog.yaml valida (el loader no tira errores)
- Los modelos nuevos aparecen en list_models()
- Los deprecados NO aparecen en list_models() pero SI en calculate_cost()
- El default_model sigue siendo valido
- Tests de humo pasan para al menos un modelo nuevo
```

---

## 📋 PROMPT B — Agregar un provider LLM nuevo

Usar cuando se quiera integrar un provider nuevo (ej: Mistral, Groq, Together AI, xAI Grok, Cohere) a RTB-Flow.

### Cuándo usar este prompt

Solo si **realmente** necesitás el provider. Cada provider nuevo:
- Suma superficie de mantenimiento
- Puede cambiar su API y romper tu integración
- Requiere API key, .env, documentación

**Primero validá** si el provider está disponible vía OpenCode Zen (ya tenés acceso). Si sí, agregar el modelo al catalog Zen existente es gratis (0 código nuevo).

### Cómo usar este prompt

1. Leer la doc oficial del provider nuevo
2. Completar las secciones `{...}`
3. Copiar el prompt y pegar en Claude Code
4. Validar end-to-end

---

```
Agregar un provider LLM nuevo a RTB-Flow.

## Provider a agregar

Nombre interno: {new_provider}         # snake_case, ej: mistral, groq, xai
Display name: "{Nombre bonito}"
SDK oficial disponible: {SI | NO}
SDK package: "{package-name}"          # ej: mistralai, groq (si NO, usar httpx)
Formato API: {OpenAI-compatible | Anthropic-compatible | Custom}
Docs oficiales: {URL}
Fecha de consulta: {YYYY-MM-DD}

## Auth

Env var: `{NEW_PROVIDER}_API_KEY`      # ej: MISTRAL_API_KEY
Base URL: "{URL_default}"
Base URL configurable: {SI | NO}       # si SI, agregar {NEW_PROVIDER}_BASE_URL al .env
Auth type: {bearer | x-api-key | custom}
Headers especiales requeridos: {ninguno | lista}

## Catalogo inicial de modelos

Minimo 1, idealmente 3-5:

- id: "{model-id-1}"
  family: "{claude | gpt | gemini | oss | custom}"  # si no encaja en los 4, usar "custom" y documentar
  context_window: {int}
  input_price_per_1m: {float}
  output_price_per_1m: {float}
  capabilities: [...]
  notes: "..."

## Peculiaridades del provider

Responder para cada una (SI/NO + detalle):
- JSON mode nativo: {SI/NO, como se activa}
- Streaming: {SI/NO}
- System prompt: {donde va - en messages, en parametro aparte, etc}
- Function calling: {SI/NO}
- Vision: {SI/NO}
- Rate limits conocidos: {RPM, TPM, o NOT_MENTIONED}
- Modelos con comportamiento especial: {ej: reasoning models sin temperature}
- Billing: {per-token | flat subscription | free}
- Si es OpenAI-compatible: confirmar que usage y finish_reason sigan el mismo schema

## Archivos a MODIFICAR

### 1. backend/llm/catalog.yaml

Agregar seccion nueva bajo `providers`:

```yaml
  {new_provider}:
    display_name: "{Display name}"
    base_url: "{URL}"
    api_key_env: "{NEW_PROVIDER}_API_KEY"
    auth_type: "{bearer | x-api-key}"
    default_model: "{model-id-1}"
    notes: "..."
    # solo si el provider tiene multiples endpoints segun familia (como Zen):
    # endpoints:
    #   family1: "/path1"
    #   family2: "/path2"
    models:
      - id: "{model-id-1}"
        family: "..."
        ...
```

### 2. backend/llm/{new_provider}_provider.py (CREAR)

Plantilla minima:

```python
"""
{Display name} provider.

Docs: {URL}
Catalog updated: {YYYY-MM-DD}

{warnings si aplican}
"""

import time
import httpx
from backend.llm.base import (
    LLMProvider, LLMRequest, LLMResponse, LLMUsage, LLMRole, ResponseFormat
)
from backend.llm.catalog import get_provider_info, get_model_info
from backend.llm.cost_tracker import calculate_cost
from backend.llm.exceptions import (
    LLMConfigError, LLMAPIError, LLMRateLimitError, LLMTimeoutError,
    LLMConnectionError, LLMInvalidResponseError
)
from backend.llm.retry import retry_llm


class {NewProviderName}Provider(LLMProvider):
    provider_name = "{new_provider}"
    
    def __init__(self, api_key: str, base_url: str | None = None, timeout: int = 120, max_retries: int = 3, **kwargs):
        super().__init__(api_key, timeout, max_retries, **kwargs)
        if not api_key:
            raise LLMConfigError("{NEW_PROVIDER}_API_KEY is not configured")
        
        info = get_provider_info("{new_provider}")
        self._catalog_info = info
        self.base_url = (base_url or info.base_url).rstrip("/")
        self.default_model = info.default_model
        self.available_models = [m.id for m in info.models.values() if not m.deprecated]
        
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            headers={
                # SEGUN auth_type:
                "Authorization": f"Bearer {api_key}",    # para bearer
                # "x-api-key": api_key,                   # para x-api-key
                "Content-Type": "application/json",
                "User-Agent": "RTB-Flow-LLM-Generator/1.0",
            },
        )
    
    @retry_llm(max_retries=3, base_delay=1.0)
    async def generate(self, request: LLMRequest) -> LLMResponse:
        # 1. Resolver model_id y endpoint
        # 2. Construir body segun formato del provider
        # 3. POST al endpoint
        # 4. Manejar errores (401 -> LLMConfigError, 429 -> LLMRateLimitError, 5xx -> LLMAPIError)
        # 5. Parsear respuesta y calcular cost via calculate_cost()
        # 6. Devolver LLMResponse
        ...
    
    def count_tokens(self, text: str, model: str | None = None) -> int:
        # tokenizer nativo si existe, sino char/4
        return max(1, len(text) // 4)
    
    def estimate_cost(self, usage: LLMUsage, model: str) -> float:
        return calculate_cost(model, usage.prompt_tokens, usage.completion_tokens)
    
    async def health_check(self) -> bool:
        try:
            resp = await self._client.get(f"{self.base_url}/{endpoint_de_health}")
            return resp.status_code == 200
        except Exception:
            return False
    
    async def close(self) -> None:
        await self._client.aclose()
```

### 3. backend/llm/factory.py

Agregar al import y al registry:

```python
from backend.llm.{new_provider}_provider import {NewProviderName}Provider

PROVIDER_REGISTRY = {
    "anthropic": AnthropicProvider,
    "opencode_zen": OpenCodeZenProvider,
    "{new_provider}": {NewProviderName}Provider,   # <- agregar
}
```

**NO tocar** nada mas en factory.py. El resto lee del catalog automaticamente.

### 4. backend/config.py

Agregar al Settings:

```python
{new_provider}_api_key: str = ""
# si aplica:
{new_provider}_base_url: str = "{URL_default}"
```

### 5. .env

```
{NEW_PROVIDER}_API_KEY=...
# si aplica:
{NEW_PROVIDER}_BASE_URL={URL_default}
```

### 6. requirements.txt

Si requiere SDK nuevo:
```
{package-name}>={version}
```

## Archivos a NO TOCAR

- backend/llm/base.py (interfaz universal, no cambia)
- backend/llm/exceptions.py (reutilizar jerarquia existente)
- backend/llm/retry.py (reutilizar)
- backend/llm/catalog.py (el loader funciona para cualquier provider)
- backend/llm/cost_tracker.py (lee del catalog, no hardcodea)
- Providers existentes (anthropic, opencode_zen)
- backend/ai_analysis/* (otro modulo, no tocar)
- backend/generator/* (consume la abstraccion, no sabe de providers)

## Checklist de implementacion

- [ ] Seccion del provider agregada en catalog.yaml
- [ ] Archivo {new_provider}_provider.py creado
- [ ] Clase hereda de LLMProvider y cumple el contrato (generate, count_tokens, estimate_cost, health_check)
- [ ] Lazy import del SDK dentro de __init__ (si aplica)
- [ ] generate() maneja TEXT y JSON response_format
- [ ] generate() mapea errores HTTP a excepciones normalizadas
- [ ] Registrado en factory.PROVIDER_REGISTRY
- [ ] Settings agregadas en config.py
- [ ] Variables agregadas en .env
- [ ] requirements.txt actualizado (si aplica)
- [ ] API key NUNCA se loguea
- [ ] Catalog valida: `python -c "from backend.llm.catalog import load_catalog; load_catalog()"`
- [ ] Aparece en: `python scripts/test_llm_providers.py --list-providers`
- [ ] Modelos listados: `python scripts/test_llm_providers.py --list-models --provider {new_provider}`
- [ ] Smoke test pasa: `python scripts/test_llm_providers.py --provider {new_provider} --prompt "Say ok"`
- [ ] Health check pasa: `python scripts/test_llm_providers.py --health-check-all`
- [ ] Test encoding UTF-8: prompt con `"senal >= 0.5 -> LONG"` vuelve intacto

## Reglas duras

1. NO romper providers existentes (anthropic, opencode_zen). Los tests actuales deben seguir pasando.
2. Async nativo. Si el SDK es sync, envolver en asyncio.to_thread().
3. NUNCA loguear API keys.
4. Lazy imports de SDKs dentro de __init__, no al top del modulo.
5. Headers HTTP solo ASCII.
6. Separacion de concerns: el provider NO sabe de trading, estrategias, YAMLs.
7. Errores normalizados: toda excepcion del SDK/HTTP se mapea a la jerarquia LLMError.
8. Idempotencia: get_provider() cachea instancias.
9. Documentacion inline: fecha de ultima actualizacion del catalogo.
10. Nunca commitear API keys.

## Criterio de exito

```python
import asyncio
from backend.llm.factory import get_provider, list_available_providers
from backend.llm.base import LLMRequest, LLMMessage, LLMRole

async def main():
    providers = [p["name"] for p in list_available_providers()]
    assert "{new_provider}" in providers, f"Provider no registrado: {providers}"
    
    try:
        provider = get_provider("{new_provider}")
        resp = await provider.generate(LLMRequest(
            messages=[LLMMessage(LLMRole.USER, "Say ok")],
            max_tokens=10,
        ))
        print(f"{new_provider}: {resp.content!r} | ${resp.usage.estimated_cost_usd:.6f}")
    except Exception as e:
        print(f"{new_provider}: SKIP ({type(e).__name__}: {e})")

asyncio.run(main())
```

Debe mostrar el provider respondiendo (o skippeando limpio si falta API key).
```

---

## 📋 PROMPT C — Agregar un modelo nuevo a un provider existente (versión corta)

Atajo rápido cuando solo hay que sumar UN modelo. Es un subset del Prompt A para casos simples.

```
Agregar un modelo nuevo al catalogo LLM de RTB-Flow.

Archivo a editar: backend/llm/catalog.yaml

Provider: {anthropic | opencode_zen}

Agregar bajo `providers.{provider}.models`:

- id: "{nuevo-modelo-id}"
  family: "{claude | gpt | gemini | oss}"
  context_window: {int}
  input_price_per_1m: {float}
  output_price_per_1m: {float}
  capabilities: [...]
  notes: "{opcional}"

Fuente: {URL doc oficial}
Fecha: {YYYY-MM-DD}

NO tocar ningun .py.

Validar despues:
  python scripts/test_llm_providers.py --list-models --provider {provider}
  python scripts/test_llm_providers.py --provider {provider} --model "{nuevo-modelo-id}" --prompt "Say ok"
```

---

## Troubleshooting

### "Catalog file not found"

```
LLMConfigError: Catalog file not found: backend/llm/catalog.yaml
```

**Causa:** el archivo se borró, renombró o moviste el repo sin él.
**Solución:** restaurar desde git: `git checkout backend/llm/catalog.yaml`

### "Model 'X' not found in provider 'Y'"

```
LLMConfigError: Model 'claude-sonnet-5' not found in provider 'anthropic'. Available: [...]
```

**Causa:** pediste un modelo que no está en el catalog.
**Solución:** agregarlo al catalog.yaml siguiendo Prompt A o C, o usar uno de los disponibles.

### "provider 'X' default_model 'Y' not in models list"

```
LLMConfigError: provider 'anthropic' default_model 'claude-old' not in models list
```

**Causa:** el default_model está marcado como deprecated o fue borrado del catalog.
**Solución:** cambiar `default_model` en catalog.yaml a uno que exista y NO esté deprecated.

### Cambié catalog.yaml y no se reflejan los cambios

**Causa:** el loader cachea con `@lru_cache`. Hay que reiniciar el backend.
**Solución:**

```bash
# Si estás con el supervisor:
python scripts/supervisor.py stop
python scripts/supervisor.py start

# En scripts puntuales (test_llm_providers.py, run_backtest.py) no hay cache
# porque el proceso es efímero.
```

### "401 Unauthorized" al llamar a Zen/Anthropic

**Causa:** API key inválida, expirada o mal copiada en .env.
**Solución:**
1. Verificar que la key en .env no tenga espacios ni comillas de más
2. Regenerar la key desde el dashboard del provider
3. Reiniciar el backend (las settings se cargan al arrancar)

### Los precios de mis reportes no coinciden con la factura

**Causa:** el catalog.yaml tiene precios desactualizados.
**Solución:** actualizar con Prompt A y documentar la fecha de cambio.

---

## Historial de cambios al catalog

Llevar registro acá de cada actualización mayor:

| Fecha | Provider | Cambio | Autor |
|-------|----------|--------|-------|
| 2026-04-16 | anthropic, opencode_zen | Creación inicial del catálogo unificado | RTB-Flow v1.0 |
| | | | |
| | | | |

---

## Referencias

- **OpenCode Zen docs:** https://opencode.ai/docs/es/zen
- **Anthropic models:** https://docs.anthropic.com/en/docs/models
- **Proyecto:** [`CLAUDE.md`](../CLAUDE.md) — contexto general de RTB-Flow
- **Código fuente capa LLM:** `backend/llm/`
- **Tests de humo:** `scripts/test_llm_providers.py`
