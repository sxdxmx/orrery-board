import Mathlib

/-!
# Putnam 2026 C3

The problem text is not copied here: see problem C3 in `problems/putnam2026.pdf` (as text in
`problems/putnam2026.txt`), which `setup.sh` fetches from the Putnam Archive.

Coordinates: the vertices of the tiling are the pairs `(i, j)` of natural numbers with
`i + j ≤ n` (the point `i·u + j·v` for two unit vectors `u`, `v` at 60°). Two vertices are joined
by an edge of the tiling exactly when they differ by `(±1, 0)`, `(0, ±1)` or `±(1, -1)`. A path
with `m` vertices is an injective map `f : Fin m → ℕ × ℕ` whose consecutive values are joined by
edges. A coloring is a map `ℕ × ℕ → Bool` (its values off the triangle do not matter).
-/

theorem putnam_2026_c3 (n : ℕ) (hn : 0 < n) (color : ℕ × ℕ → Bool) :
    ∃ f : Fin (⌈(2 * n : ℝ) / 3⌉₊ + 1) → ℕ × ℕ, Function.Injective f ∧
      (∀ i, (f i).1 + (f i).2 ≤ n) ∧ (∃ c : Bool, ∀ i, color (f i) = c) ∧
      ∀ i j : Fin (⌈(2 * n : ℝ) / 3⌉₊ + 1), (j : ℕ) = i + 1 →
        ((f i).1 = (f j).1 ∧ ((f i).2 + 1 = (f j).2 ∨ (f j).2 + 1 = (f i).2)) ∨
        ((f i).2 = (f j).2 ∧ ((f i).1 + 1 = (f j).1 ∨ (f j).1 + 1 = (f i).1)) ∨
        ((f i).1 + 1 = (f j).1 ∧ (f j).2 + 1 = (f i).2) ∨
        ((f j).1 + 1 = (f i).1 ∧ (f i).2 + 1 = (f j).2) := by
  sorry
