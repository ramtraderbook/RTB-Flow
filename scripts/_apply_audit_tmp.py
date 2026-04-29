"""Temporary script: apply role_hint audit changes to semantic_catalog.yaml."""
import sys

CATALOG_PATH = "backend/llm/semantic_catalog.yaml"

def replace_role_hint(text, indicator_name, new_role):
    lines = text.split("\n")
    in_target = False
    result = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("- name:"):
            raw = stripped.split(":", 1)[1].strip()
            name_val = raw.strip('"').strip("'")
            in_target = (name_val == indicator_name)
        elif in_target and stripped.startswith("role_hint:"):
            old_role = stripped.split(":", 1)[1].strip()
            if old_role != new_role:
                line = line.replace(old_role, new_role, 1)
                print(f"  Changed {indicator_name}: {old_role} -> {new_role}")
            in_target = False
        result.append(line)
    return "\n".join(result)


with open(CATALOG_PATH, encoding="utf-8") as f:
    content = f.read()

# 1. price_*_tap: trigger -> either  (persistent 300s window, not one-shot event)
price_tap = [
    "price_high_daily_tap", "price_low_daily_tap",
    "price_high_weekly_tap", "price_low_weekly_tap",
    "price_high_monthly_tap", "price_low_monthly_tap",
    "price_high_quarterly_tap", "price_low_quarterly_tap",
    "price_high_semiannual_tap", "price_low_semiannual_tap",
    "price_high_annual_tap", "price_low_annual_tap",
]
for ind in price_tap:
    content = replace_role_hint(content, ind, "either")

# 2. cvd_divergence_{tf}: trigger -> either  (recalculated every cycle, stays active for N bars)
cvd_div = [
    "cvd_divergence_5m", "cvd_divergence_15m", "cvd_divergence_1h",
    "cvd_divergence_4h", "cvd_divergence_1D",
]
for ind in cvd_div:
    content = replace_role_hint(content, ind, "either")

# 3. net_divergence: trigger -> either  (continuous 4H lookback, not puntual)
content = replace_role_hint(content, "net_divergence", "either")

# 4. oi_longs_entering_* / oi_shorts_entering_*: trigger -> filter
#    (continuous boolean condition: OI up + price up — not a one-shot event)
oi_indicators = [
    "oi_longs_entering_5m", "oi_shorts_entering_5m",
    "oi_longs_entering_15m", "oi_shorts_entering_15m",
    "oi_longs_entering_1h", "oi_shorts_entering_1h",
    "oi_longs_entering_4h", "oi_shorts_entering_4h",
    "oi_longs_entering_1D", "oi_shorts_entering_1D",
]
for ind in oi_indicators:
    content = replace_role_hint(content, ind, "filter")

with open(CATALOG_PATH, "w", encoding="utf-8") as f:
    f.write(content)

print("Done. semantic_catalog.yaml updated.")
