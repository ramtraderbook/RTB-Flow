"""Memoria persistente del LLM Generator (Nivel 1: resultados validados).

Append-only. El LLM solo LEE; el orquestador escribe tras pasar fitness.
"""
from backend.generator.memory.reader import MemoryReader
from backend.generator.memory.writer import MemoryWriter, MemoryEntry

__all__ = ["MemoryReader", "MemoryWriter", "MemoryEntry"]
