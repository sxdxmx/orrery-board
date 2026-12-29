import Mathlib

/-!
# Putnam 2026 D2

The problem text is not copied here: see problem D2 in `problems/putnam2026.pdf` (as text in
`problems/putnam2026.txt`), which `setup.sh` fetches from the Putnam Archive.

`d` is given by the two properties that make it the greatest common divisor.
-/

theorem putnam_2026_d2 (k : ℕ) (hk : 0 < k) (S : ℕ → ℕ)
    (hS : ∀ n, S n = {x : Fin k → ℤ | ∑ i, x i ^ 2 = (n : ℤ)}.ncard) (d : ℕ)
    (hd : ∀ n, 0 < n → d ∣ S n) (hd' : ∀ e, (∀ n, 0 < n → e ∣ S n) → e ∣ d) :
    d - 1 ∣ ∑ m ∈ k.divisors, m := by
  sorry
