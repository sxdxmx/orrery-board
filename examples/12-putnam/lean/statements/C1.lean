import Mathlib

/-!
# Putnam 2026 C1

The problem text is not copied here: see problem C1 in `problems/putnam2026.pdf` (as text in
`problems/putnam2026.txt`), which `setup.sh` fetches from the Putnam Archive.

A quintuple is a function `v : Fin 5 → ℤ`, with `(a, b, c, d, e) = (v 0, v 1, v 2, v 3, v 4)`.
`putnam_2026_c1_solution` is the answer: replace its `sorry` with an explicit number.
-/

/-- The answer: an explicit number. -/
abbrev putnam_2026_c1_solution : ℕ := sorry

theorem putnam_2026_c1 :
    {v : Fin 5 → ℤ | (∀ i, -100 ≤ v i ∧ v i ≤ 100) ∧
      (Nat.factorial 2 : ℚ) ^ v 0 * (Nat.factorial 3 : ℚ) ^ v 1 * (Nat.factorial 4 : ℚ) ^ v 2 *
        (Nat.factorial 5 : ℚ) ^ v 3 * (Nat.factorial 6 : ℚ) ^ v 4 = 1}.ncard =
      putnam_2026_c1_solution := by
  sorry
