import Mathlib

/-!
# Putnam 2026 C2

The problem text is not copied here: see problem C2 in `problems/putnam2026.pdf` (as text in
`problems/putnam2026.txt`), which `setup.sh` fetches from the Putnam Archive.

`r i` stands for `r_{i+1}`.
-/

theorem putnam_2026_c2 (n : ℕ) (r : Fin n → ℝ) (hr : ∀ i, 0 < r i)
    (hinj : Function.Injective r) :
    ∃ x : ℝ, 0 < x ∧ StrictMono fun i : Fin n => Real.sin (Real.exp (r i * x)) := by
  sorry
