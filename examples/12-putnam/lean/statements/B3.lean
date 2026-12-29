import Mathlib

/-!
# Putnam 2026 B3

The problem text is not copied here: see problem B3 in `problems/putnam2026.pdf` (as text in
`problems/putnam2026.txt`), which `setup.sh` fetches from the Putnam Archive.
-/

theorem putnam_2026_b3 (n : ℕ) (hn : 0 < n) (F : Finset (Finset ℕ)) (hFcard : F.card = n)
    (hF : ∀ S ∈ F, S ⊆ Finset.Icc 1 n ∧ S.Nonempty)
    (hcond : ∀ S ∈ F, ∀ T ∈ F, S ≠ T →
      ((S ∩ T).card : ℝ) ≤ 7 / 9 * ((S.card : ℝ) * T.card / n)) :
    ∃ S ∈ F, S.card ≤ 3 := by
  sorry
