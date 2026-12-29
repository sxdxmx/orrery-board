import Mathlib

/-!
# Putnam 2026 B1

The problem text is not copied here: see problem B1 in `problems/putnam2026.pdf` (as text in
`problems/putnam2026.txt`), which `setup.sh` fetches from the Putnam Archive.

An outcome of `n` flips is a function `ω : Fin n → Bool` (`true` is heads); all `2ⁿ` outcomes are
equally likely. `putnam_2026_b1_solution` is the answer: replace its `sorry` with an explicit set.
-/

/-- The answer: an explicit set. -/
abbrev putnam_2026_b1_solution : Set ℕ := sorry

theorem putnam_2026_b1 (P : ℕ → ℝ)
    (hP : ∀ n, P n = ((Finset.univ.filter fun ω : Fin n → Bool =>
      4 ∣ (Finset.univ.filter fun i => ω i = true).card).card : ℝ) / 2 ^ n) :
    {n : ℕ | 0 < n ∧ P n = 1 / 4} = putnam_2026_b1_solution := by
  sorry
