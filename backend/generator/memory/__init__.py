"""Memoria persistente del LLM Generator.

Nivel 1 — resultados validados (winning_strategies.yaml):
  Append-only. Solo winners que pasaron fitness gates.

Nivel 2 — near-misses (near_misses.yaml) + lecciones agregadas (MemoryAnalyzer):
  Near-misses: iteraciones con señal útil que no pasaron fitness.
  MemoryAnalyzer: calcula lecciones agregadas para inyectar en prompt.
  Anti-overfit: min_samples, evidencia etiquetada, sin thresholds exactos.

El LLM solo LEE; el orquestador escribe tras pasar fitness (winners)
o tras detectar señal útil en fallo (near-misses).
"""
from backend.generator.memory.reader import MemoryReader
from backend.generator.memory.writer import MemoryWriter, MemoryEntry, NearMissWriter
from backend.generator.memory.analyzer import MemoryAnalyzer

__all__ = ["MemoryReader", "MemoryWriter", "MemoryEntry", "NearMissWriter", "MemoryAnalyzer"]
