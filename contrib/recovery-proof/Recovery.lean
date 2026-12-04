/- SPDX-License-Identifier: GPL-3.0-only -/
import Lean

namespace Recovery

inductive Field where
  | start | finish | lower | upper

/-- Each conjunction is a strict projection test. Contact is an intersection. -/
def separationClauses : List (List (Field × Field)) :=
  [[(.start, .lower), (.finish, .lower)], [(.upper, .start), (.upper, .finish)]]

def separates (value : Field → Int) : Bool :=
  separationClauses.any fun clause =>
    clause.all fun (a, b) => decide (value a < value b)

def projection (start finish lower upper : Int) : Field → Int
  | .start => start
  | .finish => finish
  | .lower => lower
  | .upper => upper

theorem separates_exact (a b lo hi : Int) :
    separates (projection a b lo hi) = true ↔
      (a < lo ∧ b < lo) ∨ (hi < a ∧ hi < b) := by
  simp [separates, separationClauses, projection]

private theorem weighted_lt (a b c u v : Int) (ha : a < c) (hb : b < c)
    (hu : 0 ≤ u) (hv : 0 ≤ v) (h : 0 < u + v) :
    u * a + v * b < (u + v) * c := by
  rw [Int.add_mul]
  by_cases hp : 0 < u
  · have x := Int.mul_lt_mul_of_pos_left ha hp
    have y := Int.mul_le_mul_of_nonneg_left (Int.le_of_lt hb) hv
    omega
  · have hp' : 0 < v := by omega
    have x := Int.mul_le_mul_of_nonneg_left (Int.le_of_lt ha) hu
    have y := Int.mul_lt_mul_of_pos_left hb hp'
    omega

private theorem lt_weighted (a b c u v : Int) (ha : c < a) (hb : c < b)
    (hu : 0 ≤ u) (hv : 0 ≤ v) (h : 0 < u + v) :
    (u + v) * c < u * a + v * b := by
  rw [Int.add_mul]
  by_cases hp : 0 < u
  · have x := Int.mul_lt_mul_of_pos_left ha hp
    have y := Int.mul_le_mul_of_nonneg_left (Int.le_of_lt hb) hv
    omega
  · have hp' : 0 < v := by omega
    have x := Int.mul_le_mul_of_nonneg_left (Int.le_of_lt ha) hu
    have y := Int.mul_lt_mul_of_pos_left hb hp'
    omega

/-- No projected point between the two endpoints can lie in the closed interval.
    The integer weights encode every rational position along the segment. -/
theorem separates_swept_segment (a b lo hi u v : Int)
    (hu : 0 ≤ u) (hv : 0 ≤ v) (h : 0 < u + v)
    (clear : separates (projection a b lo hi) = true) :
    ¬ ((u + v) * lo ≤ u * a + v * b ∧ u * a + v * b ≤ (u + v) * hi) := by
  rcases (separates_exact a b lo hi).mp clear with ⟨ha, hb⟩ | ⟨ha, hb⟩
  · have bound := weighted_lt a b lo u v ha hb hu hv h
    omega
  · have bound := lt_weighted a b hi u v ha hb hu hv h
    omega

def lowerSupport (normal low high : Int) : Int :=
  normal * (if 0 ≤ normal then low else high)

def upperSupport (normal low high : Int) : Int :=
  normal * (if 0 ≤ normal then high else low)

theorem signed_projection_bounds (n lo hi p : Int) (hl : lo ≤ p) (hh : p ≤ hi) :
    lowerSupport n lo hi ≤ n * p ∧ n * p ≤ upperSupport n lo hi := by
  by_cases h : 0 ≤ n
  · simp [lowerSupport, upperSupport, h]
    exact ⟨Int.mul_le_mul_of_nonneg_left hl h, Int.mul_le_mul_of_nonneg_left hh h⟩
  · have h' : n ≤ 0 := by omega
    simp [lowerSupport, upperSupport, h]
    exact ⟨Int.mul_le_mul_of_nonpos_left h' hh, Int.mul_le_mul_of_nonpos_left h' hl⟩

structure Point where
  x : Int
  y : Int
  z : Int

def dot (n p : Point) : Int := n.x * p.x + n.y * p.y + n.z * p.z

def inside (p lo hi : Point) : Prop :=
  (lo.x ≤ p.x ∧ p.x ≤ hi.x) ∧ (lo.y ≤ p.y ∧ p.y ≤ hi.y) ∧ (lo.z ≤ p.z ∧ p.z ≤ hi.z)

def lower (n lo hi : Point) : Int :=
  lowerSupport n.x lo.x hi.x + lowerSupport n.y lo.y hi.y + lowerSupport n.z lo.z hi.z

def upper (n lo hi : Point) : Int :=
  upperSupport n.x lo.x hi.x + upperSupport n.y lo.y hi.y + upperSupport n.z lo.z hi.z

/-- Projections of every point in a box are bounded by its extreme corners. -/
theorem box_projection_bounds (n p lo hi : Point) (h : inside p lo hi) :
    lower n lo hi ≤ dot n p ∧ dot n p ≤ upper n lo hi := by
  rcases h with ⟨⟨lx, hx⟩, ⟨ly, hy⟩, ⟨lz, hz⟩⟩
  have x := signed_projection_bounds n.x lo.x hi.x p.x lx hx
  have y := signed_projection_bounds n.y lo.y hi.y p.y ly hy
  have z := signed_projection_bounds n.z lo.z hi.z p.z lz hz
  unfold dot lower upper
  omega

def scale (k : Int) (p : Point) : Point := ⟨k*p.x, k*p.y, k*p.z⟩
def add (p q : Point) : Point := ⟨p.x+q.x, p.y+q.y, p.z+q.z⟩

/-- A separating certificate excludes the whole line segment from the 3D box. -/
theorem box_certificate_sound (n a b lo hi : Point) (u v : Int)
    (hu : 0 ≤ u) (hv : 0 ≤ v) (h : 0 < u + v)
    (clear : separates (projection (dot n a) (dot n b) (lower n lo hi) (upper n lo hi)) = true) :
    ¬ inside (add (scale u a) (scale v b)) (scale (u + v) lo) (scale (u + v) hi) := by
  intro hit
  have bounds := box_projection_bounds n _ _ _ hit
  have supportLow (k m l r : Int) :
      lowerSupport m (k*l) (k*r) = k * lowerSupport m l r := by
    by_cases hm : 0 ≤ m <;> simp [lowerSupport, hm, Int.mul_assoc, Int.mul_left_comm]
  have supportHigh (k m l r : Int) :
      upperSupport m (k*l) (k*r) = k * upperSupport m l r := by
    by_cases hm : 0 ≤ m <;> simp [upperSupport, hm, Int.mul_assoc, Int.mul_left_comm]
  simp only [dot, lower, upper, add, scale, supportLow, supportHigh,
    Int.mul_add, Int.mul_assoc, Int.mul_left_comm] at bounds
  have safe := separates_swept_segment (dot n a) (dot n b) (lower n lo hi) (upper n lo hi) u v hu hv h clear
  apply safe
  simp only [dot, lower, upper, Int.mul_add, Int.mul_assoc, Int.mul_left_comm]
  omega

/-- A translating rectangular component can overlap a padded obstacle only
    inside its configuration-space interval, in each independent dimension. -/
theorem padded_translation_bounds (q bodyLo bodyHi obsLo obsHi margin : Int) :
    (q + bodyLo ≤ obsHi + margin ∧ obsLo - margin ≤ q + bodyHi) ↔
    (obsLo - bodyHi - margin ≤ q ∧ q ≤ obsHi - bodyLo + margin) := by
  omega

theorem fixed_axis_inactive (bodyLo bodyHi obsLo obsHi margin : Int)
    (disjoint : obsHi - bodyLo + margin < 0 ∨ 0 < obsLo - bodyHi - margin) :
    ¬ (bodyLo ≤ obsHi + margin ∧ obsLo - margin ≤ bodyHi) := by
  omega

theorem outward_bounds_enclose (lo hi roundedLo roundedHi p : Int)
    (widerLo : roundedLo ≤ lo) (widerHi : hi ≤ roundedHi) (h : lo ≤ p ∧ p ≤ hi) :
    roundedLo ≤ p ∧ p ≤ roundedHi := by
  omega

private theorem weighted_interval (a b lo hi u v : Int)
    (ha : lo ≤ a ∧ a ≤ hi) (hb : lo ≤ b ∧ b ≤ hi) (hu : 0 ≤ u) (hv : 0 ≤ v) :
    (u + v) * lo ≤ u * a + v * b ∧ u * a + v * b ≤ (u + v) * hi := by
  have x := Int.mul_le_mul_of_nonneg_left ha.1 hu
  have y := Int.mul_le_mul_of_nonneg_left hb.1 hv
  have z := Int.mul_le_mul_of_nonneg_left ha.2 hu
  have w := Int.mul_le_mul_of_nonneg_left hb.2 hv
  simp only [Int.add_mul]
  omega

/-- A linear segment between two in-bounds waypoints stays inside rectangular travel. -/
theorem travel_is_convex (a b lo hi : Point) (u v : Int)
    (ha : inside a lo hi) (hb : inside b lo hi) (hu : 0 ≤ u) (hv : 0 ≤ v) :
    inside (add (scale u a) (scale v b)) (scale (u + v) lo) (scale (u + v) hi) :=
  ⟨weighted_interval _ _ _ _ _ _ ha.1 hb.1 hu hv,
   weighted_interval _ _ _ _ _ _ ha.2.1 hb.2.1 hu hv,
   weighted_interval _ _ _ _ _ _ ha.2.2 hb.2.2 hu hv⟩

inductive Verdict where
  | unknown | outside | blocked | clear
  deriving DecidableEq

def verdict (trusted insideTravel separated : Bool) : Verdict :=
  if !trusted then .unknown else if !insideTravel then .outside else if !separated then .blocked else .clear

theorem unknown_z (insideTravel separated : Bool) :
    verdict false insideTravel separated = .unknown := rfl

theorem clear_requires_trust_and_checks (trusted insideTravel separated : Bool) :
    verdict trusted insideTravel separated = .clear ↔
      trusted = true ∧ insideTravel = true ∧ separated = true := by
  cases trusted <;> cases insideTravel <;> cases separated <;> decide

def routeSeparated (checks : List Bool) : Bool := checks.all id

theorem route_checks_all (checks : List Bool) (h : routeSeparated checks = true) :
    ∀ check ∈ checks, check = true := by
  simpa [routeSeparated] using h

structure Certificate where
  normal : Point
  start : Point
  finish : Point
  low : Point
  high : Point

def Certificate.valid (c : Certificate) : Bool :=
  separates (projection (dot c.normal c.start) (dot c.normal c.finish)
    (lower c.normal c.low c.high) (upper c.normal c.low c.high))

/-- A clear route certificate excludes intersection for every supplied
    segment and obstacle pair independently. -/
theorem route_certificate_sound (certificates : List Certificate) (trusted reachable : Bool)
    (clear : verdict trusted reachable (routeSeparated (certificates.map Certificate.valid)) = .clear)
    (c : Certificate) (member : c ∈ certificates) (u v : Int)
    (hu : 0 ≤ u) (hv : 0 ≤ v) (h : 0 < u + v) :
    ¬ inside (add (scale u c.start) (scale v c.finish)) (scale (u + v) c.low) (scale (u + v) c.high) := by
  have checked := ((clear_requires_trust_and_checks _ _ _).mp clear).2.2
  have valid := route_checks_all _ checked _ (List.mem_map_of_mem member)
  exact box_certificate_sound _ _ _ _ _ _ _ hu hv h valid

def Field.python : Field → String
  | .start => "start"
  | .finish => "finish"
  | .lower => "lower"
  | .upper => "upper"

def Verdict.python : Verdict → String
  | .unknown => "unknown"
  | .outside => "outside"
  | .blocked => "blocked"
  | .clear => "clear"

def pythonKernel : String :=
  let clauses := separationClauses.map fun clause =>
    "(" ++ String.intercalate " and " (clause.map fun (a, b) => a.python ++ " < " ++ b.python) ++ ")"
  let values := [false, true]
  let decisions := values.flatMap fun trusted => values.flatMap fun travel =>
    values.map fun separated => "'" ++ (verdict trusted travel separated).python ++ "'"
  "def projection_separates(start, finish, lower, upper):\n" ++
  "    return " ++ String.intercalate " or " clauses ++ "\n\n\n" ++
  "_ROUTE_VERDICTS = (" ++ String.intercalate ", " decisions ++ ")\n"

end Recovery

#print axioms Recovery.box_certificate_sound
#print axioms Recovery.padded_translation_bounds
#print axioms Recovery.fixed_axis_inactive
#print axioms Recovery.outward_bounds_enclose
#print axioms Recovery.travel_is_convex
#print axioms Recovery.unknown_z
#print axioms Recovery.clear_requires_trust_and_checks
#print axioms Recovery.route_checks_all
#print axioms Recovery.route_certificate_sound

def main : IO Unit := IO.print Recovery.pythonKernel
