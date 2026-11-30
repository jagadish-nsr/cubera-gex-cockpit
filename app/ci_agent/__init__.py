"""Continuous-improvement agent: shared store, backlog register, monitor, evaluator.

Decision support only. The agent observes production read-only, logs gaps to a
backlog register, and changes code only after an operator approves the exact
plan (gate 1). Promotion to prod stays a human ``scripts/promote.sh`` run
(gate 2). It never places or stages an order.
"""
