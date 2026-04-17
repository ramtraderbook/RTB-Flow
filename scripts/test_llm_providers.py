"""Script de validacion del modulo LLM — RTB-Flow v1.0.

Uso:
    python scripts/test_llm_providers.py --health-check-all
    python scripts/test_llm_providers.py --list-providers
    python scripts/test_llm_providers.py --list-models
    python scripts/test_llm_providers.py --list-models --provider opencode_zen
    python scripts/test_llm_providers.py --provider anthropic --prompt "di hola"
    python scripts/test_llm_providers.py --provider opencode_zen --model qwen3.6-plus --prompt "di hola"
    python scripts/test_llm_providers.py --provider anthropic --prompt "di hola" --json-mode
    python scripts/test_llm_providers.py --cost
"""

from __future__ import annotations

import argparse
import asyncio
import io
import sys
from pathlib import Path

# Reconfigurar stdout a UTF-8 si es necesario (Windows con encoding no-UTF)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
elif sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

# Agregar el directorio raiz al path para imports relativos
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


async def cmd_list_models(provider_name: str | None = None) -> None:
    """Lista modelos disponibles con costos y context window.

    Si el provider es opencode_zen, agrupa por familia (gpt/claude/gemini/oss).
    """
    from backend.llm.factory import list_available_models

    label = f"proveedor: {provider_name}" if provider_name else "todos los proveedores"
    print(f"\n=== Modelos LLM disponibles ({label}) ===")
    models = list_available_models(provider_name)
    if not models:
        print("  (ninguno encontrado)")
        print()
        return

    if provider_name and provider_name.lower() == "opencode_zen":
        # Agrupar por familia
        by_family: dict[str, list] = {}
        for m in models:
            fam = m.get("family") or "unknown"
            by_family.setdefault(fam, []).append(m)
        for family, fam_models in sorted(by_family.items()):
            print(f"\n  [{family.upper()}]")
            for m in fam_models:
                _print_model_row(m)
    else:
        for m in models:
            _print_model_row(m)
    print()


def _print_model_row(m: dict) -> None:
    """Imprime una fila de modelo con formato uniforme."""
    cw = f"{m['context_window']:,}" if m.get("context_window") else "?"
    cost_in = m.get("input_cost", 0.0)
    cost_out = m.get("output_cost", 0.0)
    deprecated = " [DEPRECATED]" if m.get("deprecated") else ""
    cost_str = "free" if (cost_in == 0.0 and cost_out == 0.0) else f"${cost_in:.3f}/${cost_out:.3f} per 1M"
    print(f"  {m['provider']:12s} | {m['model']:32s} | ctx {cw:>10s} | {cost_str}{deprecated}")


async def cmd_list_providers() -> None:
    """Lista proveedores y estado de configuracion."""
    from backend.llm.factory import get_provider_info

    print("\n=== Proveedores LLM soportados ===")
    for info in get_provider_info():
        status = "OK" if info["configured"] else "SIN API KEY"
        print(f"  {info['provider']:14s} | {status:12s} | default: {info['default_model']}")
        print(f"                 modelos ({len(info['models'])}): {', '.join(info['models'][:5])}", end="")
        if len(info['models']) > 5:
            print(f" ... (+{len(info['models']) - 5} mas)", end="")
        print()
    print()


async def cmd_health_check_all() -> None:
    """Ejecuta health-check en todos los proveedores configurados.

    Los proveedores sin API key se saltan sin error.
    """
    from backend.llm.factory import get_provider, get_provider_info

    print("\n=== Health Check de Proveedores LLM ===")
    any_ok = False
    any_fail = False

    for info in get_provider_info():
        name = info["provider"]
        if not info["configured"]:
            print(f"  [{name:14s}] SKIP -- Sin API key")
            continue

        print(f"  [{name:14s}] Verificando...", end=" ", flush=True)
        try:
            provider = get_provider(name)
            result = await provider.health_check()
            latency = result.get("latency_ms", "?")
            if result.get("ok"):
                print(f"OK ({latency}ms) -- {result.get('detail', '')}")
                any_ok = True
            else:
                print(f"FAIL -- {result.get('detail', 'unknown')}")
                any_fail = True
        except Exception as exc:
            print(f"ERROR -- {exc}")
            any_fail = True

    print()
    if any_ok:
        print("Al menos un proveedor responde correctamente.")
    if any_fail:
        print("Algunos proveedores fallaron.")
    if not any_ok and not any_fail:
        print("Ningun proveedor configurado -- health-check saltado.")


async def cmd_generate(provider_name: str, prompt: str, model: str | None = None, json_mode: bool = False) -> None:
    """Ejecuta una completion de prueba en el proveedor indicado."""
    from backend.llm.base import LLMMessage, LLMRequest, LLMRole, ResponseFormat
    from backend.llm.factory import get_provider

    response_format = ResponseFormat.JSON if json_mode else ResponseFormat.TEXT
    model_label = model or "(default)"
    print(f"\n=== Generate de prueba -- proveedor: {provider_name} | modelo: {model_label} ===")
    if json_mode:
        print("  Modo: JSON")
    try:
        provider = get_provider(provider_name, model=model)
        request = LLMRequest(
            system_prompt="Responde de forma muy breve (una linea).",
            model=model,
            max_tokens=128,
            temperature=0.3,
            response_format=response_format,
        )
        request.messages.append(LLMMessage(role=LLMRole.USER, content=prompt))

        print(f"Enviando: '{prompt}'")
        response = await provider.generate(request)
        print(f"Respuesta ({response.model}): {response.content.strip()}")
        print(
            f"Tokens -- prompt: {response.usage.prompt_tokens}, "
            f"completion: {response.usage.completion_tokens}, "
            f"total: {response.usage.total_tokens}"
        )
        print(f"Latencia: {response.latency_ms}ms | finish_reason: {response.finish_reason}")
    except Exception as exc:
        print(f"Error: {exc}")
        sys.exit(1)


async def cmd_cost_report() -> None:
    """Muestra el reporte de costos acumulados en esta sesion."""
    from backend.llm.cost_tracker import cost_tracker

    report = cost_tracker.get_report()
    print("\n=== Reporte de Costos LLM ===")
    print(f"  Total llamadas: {report['total_calls']}")
    print(f"  Costo total estimado: ${report['total_cost_usd']:.6f} USD")
    if report.get("by_provider"):
        for provider_name, models in report["by_provider"].items():
            for model, stats in models.items():
                avg_lat = stats.get("avg_latency_ms", 0)
                print(
                    f"  {provider_name}/{model}: {stats['calls']} llamadas, "
                    f"{stats['prompt_tokens']}+{stats['completion_tokens']} tokens, "
                    f"${stats['estimated_cost_usd']:.6f}, "
                    f"lat media: {avg_lat:.0f}ms"
                )
    else:
        print("  Sin llamadas registradas.")
    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Herramienta de validacion del modulo LLM -- RTB-Flow v1.0"
    )
    parser.add_argument(
        "--health-check-all",
        action="store_true",
        help="Verifica conectividad de todos los proveedores configurados",
    )
    parser.add_argument(
        "--list-providers",
        action="store_true",
        help="Lista proveedores soportados y estado de configuracion",
    )
    parser.add_argument(
        "--provider",
        type=str,
        default=None,
        help="Proveedor a usar: anthropic|opencode_zen",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Modelo especifico a usar (override del default del provider)",
    )
    parser.add_argument(
        "--prompt",
        type=str,
        default=None,
        help="Texto de prueba para enviar al proveedor",
    )
    parser.add_argument(
        "--json-mode",
        action="store_true",
        help="Activar ResponseFormat.JSON en la llamada de prueba",
    )
    parser.add_argument(
        "--list-models",
        action="store_true",
        help="Lista modelos disponibles con costos (usar con --provider para filtrar)",
    )
    parser.add_argument(
        "--cost",
        action="store_true",
        help="Muestra reporte de costos de la sesion",
    )

    args = parser.parse_args()

    async def run() -> None:
        if args.list_providers:
            await cmd_list_providers()

        if args.list_models:
            await cmd_list_models(args.provider)

        if args.health_check_all:
            await cmd_health_check_all()

        if args.prompt:
            provider_name = args.provider or "anthropic"
            await cmd_generate(provider_name, args.prompt, model=args.model, json_mode=args.json_mode)

        if args.cost:
            await cmd_cost_report()

        if not any([args.list_providers, args.list_models, args.health_check_all, args.prompt, args.cost]):
            parser.print_help()

    asyncio.run(run())


if __name__ == "__main__":
    main()


from __future__ import annotations

import argparse
import asyncio
import io
import sys
from pathlib import Path

# Reconfigurar stdout a UTF-8 si es necesario (Windows con encoding no-UTF)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
elif sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

# Agregar el directorio raiz al path para imports relativos
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


async def cmd_list_models(provider_name: str | None = None) -> None:
    """Lista modelos disponibles con costos y context window."""
    from backend.llm.factory import list_available_models

    label = f"proveedor: {provider_name}" if provider_name else "todos los proveedores"
    print(f"\n=== Modelos LLM disponibles ({label}) ===")
    models = list_available_models(provider_name)
    if not models:
        print("  (ninguno encontrado)")
    for m in models:
        cw = f"{m['context_window']:,}" if m['context_window'] else "?"
        cost_in = m['input_cost']
        cost_out = m['output_cost']
        cost_str = "free (subscription)" if (cost_in == 0.0 and cost_out == 0.0) else f"${cost_in:.3f}/${cost_out:.3f} per 1M"
        print(f"  {m['provider']:12s} | {m['model']:30s} | ctx {cw:>10s} | {cost_str}")
    print()


async def cmd_list_providers() -> None:
    """Lista proveedores y estado de configuracion."""
    from backend.llm.factory import get_provider_info

    print("\n=== Proveedores LLM soportados ===")
    for info in get_provider_info():
        status = "OK" if info["configured"] else "SIN API KEY"
        print(f"  {info['provider']:12s} | {status:12s} | default: {info['default_model']}")
        print(f"               modelos: {', '.join(info['models'])}")
    print()


async def cmd_health_check_all() -> None:
    """Ejecuta health-check en todos los proveedores configurados.

    Los proveedores sin API key se saltan sin error.
    """
    from backend.llm.factory import get_provider, get_provider_info

    print("\n=== Health Check de Proveedores LLM ===")
    any_ok = False
    any_fail = False

    for info in get_provider_info():
        name = info["provider"]
        if not info["configured"]:
            print(f"  [{name:12s}] SKIP -- Sin API key")
            continue

        print(f"  [{name:12s}] Verificando...", end=" ", flush=True)
        try:
            provider = get_provider(name)
            result = await provider.health_check()
            latency = result.get("latency_ms", "?")
            if result.get("ok"):
                print(f"OK ({latency}ms) -- {result.get('detail', '')}")
                any_ok = True
            else:
                print(f"FAIL -- {result.get('detail', 'unknown')}")
                any_fail = True
        except Exception as exc:
            print(f"ERROR -- {exc}")
            any_fail = True

    print()
    if any_ok:
        print("Al menos un proveedor responde correctamente.")
    if any_fail:
        print("Algunos proveedores fallaron.")
    if not any_ok and not any_fail:
        print("Ningun proveedor configurado -- health-check saltado.")


async def cmd_generate(provider_name: str, prompt: str, json_mode: bool = False) -> None:
    """Ejecuta una completion de prueba en el proveedor indicado."""
    from backend.llm.base import LLMMessage, LLMRequest, LLMRole, ResponseFormat
    from backend.llm.factory import get_provider

    response_format = ResponseFormat.JSON if json_mode else ResponseFormat.TEXT
    print(f"\n=== Generate de prueba -- proveedor: {provider_name} ===")
    if json_mode:
        print("  Modo: JSON")
    try:
        provider = get_provider(provider_name)
        request = LLMRequest(
            system_prompt="Responde de forma muy breve (una linea).",
            max_tokens=128,
            temperature=0.3,
            response_format=response_format,
        )
        request.messages.append(LLMMessage(role=LLMRole.USER, content=prompt))

        print(f"Enviando: '{prompt}'")
        response = await provider.generate(request)
        print(f"Respuesta ({response.model}): {response.content.strip()}")
        print(
            f"Tokens -- prompt: {response.usage.prompt_tokens}, "
            f"completion: {response.usage.completion_tokens}, "
            f"total: {response.usage.total_tokens}"
        )
        print(f"Latencia: {response.latency_ms}ms | finish_reason: {response.finish_reason}")
    except Exception as exc:
        print(f"Error: {exc}")
        sys.exit(1)


async def cmd_cost_report() -> None:
    """Muestra el reporte de costos acumulados en esta sesion."""
    from backend.llm.cost_tracker import cost_tracker

    report = cost_tracker.get_report()
    print("\n=== Reporte de Costos LLM ===")
    print(f"  Total llamadas: {report['total_calls']}")
    print(f"  Costo total estimado: ${report['total_cost_usd']:.6f} USD")
    if report.get("by_provider"):
        for provider_name, models in report["by_provider"].items():
            for model, stats in models.items():
                avg_lat = stats.get("avg_latency_ms", 0)
                print(
                    f"  {provider_name}/{model}: {stats['calls']} llamadas, "
                    f"{stats['prompt_tokens']}+{stats['completion_tokens']} tokens, "
                    f"${stats['estimated_cost_usd']:.6f}, "
                    f"lat media: {avg_lat:.0f}ms"
                )
    else:
        print("  Sin llamadas registradas.")
    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Herramienta de validacion del modulo LLM -- RTB-Flow v1.0"
    )
    parser.add_argument(
        "--health-check-all",
        action="store_true",
        help="Verifica conectividad de todos los proveedores configurados",
    )
    parser.add_argument(
        "--list-providers",
        action="store_true",
        help="Lista proveedores soportados y estado de configuracion",
    )
    parser.add_argument(
        "--provider",
        type=str,
        default=None,
        help="Proveedor a usar: anthropic|openai|google|opencode_go|copilot",
    )
    parser.add_argument(
        "--prompt",
        type=str,
        default=None,
        help="Texto de prueba para enviar al proveedor",
    )
    parser.add_argument(
        "--json-mode",
        action="store_true",
        help="Activar ResponseFormat.JSON en la llamada de prueba",
    )
    parser.add_argument(
        "--list-models",
        action="store_true",
        help="Lista modelos disponibles con costos (usar con --provider para filtrar)",
    )
    parser.add_argument(
        "--cost",
        action="store_true",
        help="Muestra reporte de costos de la sesion",
    )

    args = parser.parse_args()

    async def run() -> None:
        if args.list_providers:
            await cmd_list_providers()

        if args.list_models:
            await cmd_list_models(args.provider)

        if args.health_check_all:
            await cmd_health_check_all()

        if args.prompt:
            provider_name = args.provider or "anthropic"
            await cmd_generate(provider_name, args.prompt, json_mode=args.json_mode)

        if args.cost:
            await cmd_cost_report()

        if not any([args.list_providers, args.list_models, args.health_check_all, args.prompt, args.cost]):
            parser.print_help()

    asyncio.run(run())


if __name__ == "__main__":
    main()
