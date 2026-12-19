package gluless

import (
	"encoding/json"
	"math"
	"math/big"
	"strconv"
	"strings"
)

// pyNum is a JSON number as the reference runtime holds it after json.loads:
// a literal without '.', 'e' or 'E' is an exact (unbounded) integer, anything
// else a float64. Comparisons follow Python's numeric tower: int against int
// is exact, float against float is IEEE, and int against float compares the
// exact values (so 9007199254740993 != 9007199254740992.0, as in Python).
type pyNum struct {
	isInt bool
	i     *big.Int
	f     float64
}

// parsePyNum reads a number literal; an out-of-range float becomes ±Inf, as
// Python's float() does.
func parsePyNum(s string) (pyNum, bool) {
	if !strings.ContainsAny(s, ".eE") {
		i, ok := new(big.Int).SetString(strings.TrimPrefix(s, "+"), 10)
		return pyNum{isInt: true, i: i}, ok
	}
	f, err := strconv.ParseFloat(s, 64)
	if err != nil && !math.IsInf(f, 0) {
		return pyNum{}, false
	}
	return pyNum{f: f}, true
}

// toPyNum reports a decoded JSON value as a number; booleans are never numbers.
func toPyNum(v any) (pyNum, bool) {
	switch x := v.(type) {
	case json.Number:
		return parsePyNum(string(x))
	case float64:
		return pyNum{f: x}, true
	case int:
		return pyNum{isInt: true, i: big.NewInt(int64(x))}, true
	case int64:
		return pyNum{isInt: true, i: big.NewInt(x)}, true
	}
	return pyNum{}, false
}

// pyCompare orders a and b; ordered is false when either is NaN.
func pyCompare(a, b pyNum) (c int, ordered bool) {
	switch {
	case a.isInt && b.isInt:
		return a.i.Cmp(b.i), true
	case !a.isInt && !b.isInt:
		if math.IsNaN(a.f) || math.IsNaN(b.f) {
			return 0, false
		}
		switch {
		case a.f < b.f:
			return -1, true
		case a.f > b.f:
			return 1, true
		}
		return 0, true
	case a.isInt:
		c, ok := pyCompare(b, a)
		return -c, ok
	}
	// a is a float, b an integer.
	if math.IsNaN(a.f) {
		return 0, false
	}
	if math.IsInf(a.f, 0) {
		if a.f > 0 {
			return 1, true
		}
		return -1, true
	}
	r := new(big.Rat).SetFloat64(a.f)
	return r.Cmp(new(big.Rat).SetInt(b.i)), true
}

func pyEqual(a, b pyNum) bool {
	c, ok := pyCompare(a, b)
	return ok && c == 0
}

// toInt64 reads an integer-valued JSON number exactly. A json.Number integer
// literal never passes through float64, so counters above 2^53 survive a
// snapshot round-trip unchanged, as they do in the reference runtime.
func toInt64(v any) (int64, bool) {
	switch x := v.(type) {
	case json.Number:
		if i, err := x.Int64(); err == nil {
			return i, true
		}
		f, err := x.Float64()
		if err != nil || f != math.Trunc(f) || math.Abs(f) >= 1<<63 {
			return 0, false
		}
		return int64(f), true
	case int:
		return int64(x), true
	case int64:
		return x, true
	case float64:
		if x != math.Trunc(x) || math.Abs(x) >= 1<<63 {
			return 0, false
		}
		return int64(x), true
	}
	return 0, false
}

// String renders the number as the reference runtime prints it.
func (n pyNum) String() string {
	if n.isInt {
		if n.i == nil {
			return "0"
		}
		return n.i.String()
	}
	return pyFloat(n.f)
}

// addSat adds two non-negative int64 values, saturating at MaxInt64 instead of
// wrapping negative (a wrapped spend would pass any ceiling).
func addSat(a, b int64) int64 {
	if b > math.MaxInt64-a {
		return math.MaxInt64
	}
	return a + b
}
