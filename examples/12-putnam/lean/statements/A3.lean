import Mathlib

/-!
# Putnam 2026 A3

The problem text is not copied here: see problem A3 in `problems/putnam2026.pdf` (as text in
`problems/putnam2026.txt`), which `setup.sh` fetches from the Putnam Archive.

Here `f` is a function on `ℝ`; only its values on `[0, ∞)` matter.
-/

theorem putnam_2026_a3 (f : ℝ → ℝ) (hcont : ContinuousOn f (Set.Ici 0))
    (hnonneg : ∀ x ≥ 0, 0 ≤ f x)
    (hf : ∀ x ≥ 0, ∀ y ≥ 0, f x + f y + f (x + y) ≤ 1) :
    ∫ x in Set.Ioi (0 : ℝ), f x * Real.exp (-x) ≤ 1 / 3 := by
  sorry
