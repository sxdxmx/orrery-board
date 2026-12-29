import Mathlib

/-!
# Putnam 2026 B2

The problem text is not copied here: see problem B2 in `problems/putnam2026.pdf` (as text in
`problems/putnam2026.txt`), which `setup.sh` fetches from the Putnam Archive.

A pair `p : ℕ × ℕ` stands for `(r, s) = (p.1, p.2)`.
`putnam_2026_b2_solution` is the answer: replace its `sorry` with an explicit set.
-/

/-- The answer: an explicit set. -/
abbrev putnam_2026_b2_solution : Set (ℕ × ℕ) := sorry

theorem putnam_2026_b2 :
    {p : ℕ × ℕ | 0 < p.1 ∧ 0 < p.2 ∧
      ∃ a b : ℕ → ℕ, a 0 = 0 ∧ b 0 = 0 ∧
        (∀ n, a (n + 1) = p.1 ^ 2 * a n + 1) ∧ (∀ n, b (n + 1) = p.1 * p.2 * b n + 1) ∧
        ∃ n ≥ 2, b n ∣ a n} = putnam_2026_b2_solution := by
  sorry
