import Mathlib

/-!
# Putnam 2026 A2

The problem text is not copied here: see problem A2 in `problems/putnam2026.pdf` (as text in
`problems/putnam2026.txt`), which `setup.sh` fetches from the Putnam Archive.

An 11-tuple is a function `x : Fin 11 → ℝ`; `x i` stands for `x_{i+1}`.
`putnam_2026_a2_solution` is the answer: replace its `sorry` with an explicit number.
-/

/-- The answer: an explicit number. -/
abbrev putnam_2026_a2_solution : ℕ := sorry

theorem putnam_2026_a2 (X : Set (Fin 11 → ℝ))
    (hX : X = {x | (∀ i, x i ≠ 0) ∧ ∑ i, x i = 0 ∧ ∑ i : Fin 11, (((i : ℕ) : ℝ) + 1) * x i = 0}) :
    ((fun x : Fin 11 → ℝ => fun i => x i / |x i|) '' X).ncard = putnam_2026_a2_solution := by
  sorry
