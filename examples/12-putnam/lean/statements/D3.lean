import Mathlib

open Classical

/-!
# Putnam 2026 D3

The problem text is not copied here: see problem D3 in `problems/putnam2026.pdf` (as text in
`problems/putnam2026.txt`), which `setup.sh` fetches from the Putnam Archive.

Spaces `1, …, n` are `0, …, n - 1 : Fin n`. A board is `A : Fin n → Fin n → Bool`, where
`A i j = true` means an arrow from `i` to `j` (only `j < i` may carry one); it is drawn with
probability `∏_{j < i} (1/n if A i j else 1 - 1/n)`. The positions from which the player to move
has a winning strategy form the set `W` with `v ∈ W ↔ ∃ w, A v w ∧ w ∉ W` (there is exactly one
such set, since every arrow goes to a smaller space).
-/

theorem putnam_2026_d3 (n : ℕ) (hn : 2 ≤ n) :
    ∑ A ∈ Finset.univ.filter (fun A : Fin n → Fin n → Bool => ∀ i j, A i j = true → j < i),
      (if ∃ W : Set (Fin n), (∀ v, v ∈ W ↔ ∃ w, A v w = true ∧ w ∉ W) ∧
            (⟨n - 1, by omega⟩ : Fin n) ∈ W
        then ∏ i : Fin n, ∏ j : Fin n,
          (if j < i then (if A i j = true then (1 / n : ℝ) else 1 - 1 / n) else 1)
        else 0) ≤ 1 / 2 := by
  sorry
