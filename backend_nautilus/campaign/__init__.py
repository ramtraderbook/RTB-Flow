"""Capa aditiva de gobierno de campanas (design.md D-1).

Vacio a proposito: nadie fuera de `backend_nautilus/campaign/` importa este
paquete via `from backend_nautilus.campaign import ...` con re-exports -- cada
consumidor importa el modulo concreto que necesita (`campaign.states`,
`campaign.contracts`, etc.). Esto mantiene el rollback trivial (borrar el
paquete no rompe ningun `__init__` que otros hayan aprendido a depender).
"""
