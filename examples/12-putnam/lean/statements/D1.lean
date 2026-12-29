import Mathlib

/-!
# Putnam 2026 D1

The problem text is not copied here: see problem D1 in `problems/putnam2026.pdf` (as text in
`problems/putnam2026.txt`), which `setup.sh` fetches from the Putnam Archive.

`s i` stands for the side of `Q_{i+1}`. The upper right corner of `Q_{i+1}` is
`(s₁ + ⋯ + s_{i+1}, s_{i+1})`, so it lies on `xy = 1` exactly when
`(s₁ + ⋯ + s_{i+1}) · s_{i+1} = 1`.
`putnam_2026_d1_solution` is the sum: replace its `sorry` with an explicit number.
-/

/-- The answer: an explicit number. -/
noncomputable abbrev putnam_2026_d1_solution : ℝ := sorry

theorem putnam_2026_d1 (s : ℕ → ℝ) (hs : ∀ i, 0 < s i)
    (hcorner : ∀ i, (∑ j ∈ Finset.range (i + 1), s j) * s i = 1) :
    Summable (fun i => s i * s (i + 1) ^ 2) ∧
      ∑' i, s i * s (i + 1) ^ 2 = putnam_2026_d1_solution := by
  sorry
