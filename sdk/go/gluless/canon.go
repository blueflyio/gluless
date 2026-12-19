// Package gluless is the Go runtime for GluLess IR v0.1: a second
// implementation of the contract language, held to the same language-neutral
// conformance suite (conformance/v0.1) as the Python reference runtime.
package gluless

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strconv"
	"strings"
)

// canonical serializes a JSON value the way Python's json.dumps does with
// sort_keys=True. compact selects separators (",", ":") with non-ASCII kept
// (the IR canonical form behind every digest: contracts, approvals, actions,
// plans, evidence); otherwise (", ", ": ") with ASCII escaping (json.dumps
// defaults, for wire bodies and files). Byte-for-byte agreement with the reference runtime
// is what lets a contract reference or an approval cross runtimes.
func canonical(v any, compact bool) string {
	var b strings.Builder
	writeJSON(&b, v, compact)
	return b.String()
}

// Digest is "sha256:" plus the hex SHA-256 of the canonical IR form.
func Digest(v any) string {
	sum := sha256.Sum256([]byte(canonical(v, true)))
	return "sha256:" + hex.EncodeToString(sum[:])
}

func writeJSON(b *strings.Builder, v any, compact bool) {
	itemSep, keySep := ", ", ": "
	if compact {
		itemSep, keySep = ",", ":"
	}
	switch x := v.(type) {
	case nil:
		b.WriteString("null")
	case bool:
		if x {
			b.WriteString("true")
		} else {
			b.WriteString("false")
		}
	case string:
		writeString(b, x, !compact)
	case json.Number:
		b.WriteString(pyNumber(x))
	case int:
		b.WriteString(strconv.Itoa(x))
	case int64:
		b.WriteString(strconv.FormatInt(x, 10))
	case float64:
		b.WriteString(pyFloat(x))
	case map[string]any:
		keys := make([]string, 0, len(x))
		for k := range x {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		b.WriteByte('{')
		for i, k := range keys {
			if i > 0 {
				b.WriteString(itemSep)
			}
			writeString(b, k, !compact)
			b.WriteString(keySep)
			writeJSON(b, x[k], compact)
		}
		b.WriteByte('}')
	case map[string]string:
		m := make(map[string]any, len(x))
		for k, s := range x {
			m[k] = s
		}
		writeJSON(b, m, compact)
	case []any:
		b.WriteByte('[')
		for i, e := range x {
			if i > 0 {
				b.WriteString(itemSep)
			}
			writeJSON(b, e, compact)
		}
		b.WriteByte(']')
	case []string:
		a := make([]any, len(x))
		for i, s := range x {
			a[i] = s
		}
		writeJSON(b, a, compact)
	case []map[string]any:
		a := make([]any, len(x))
		for i, m := range x {
			a[i] = m
		}
		writeJSON(b, a, compact)
	default:
		panic(fmt.Sprintf("gluless: no canonical form for %T", v))
	}
}

// pyNumber renders a JSON number literal as Python would after json.loads:
// an integer literal stays an int, anything else becomes a float repr.
func pyNumber(n json.Number) string {
	s := string(n)
	if !strings.ContainsAny(s, ".eE") {
		if i, err := strconv.ParseInt(s, 10, 64); err == nil {
			return strconv.FormatInt(i, 10)
		}
		return s
	}
	f, err := strconv.ParseFloat(s, 64)
	if err != nil {
		return s
	}
	return pyFloat(f)
}

// pyFloat matches Python's float repr: shortest round-trip digits, fixed
// notation for exponents in [-4, 16), always with a fractional part.
func pyFloat(f float64) string {
	if math.IsInf(f, 1) {
		return "Infinity"
	}
	if math.IsInf(f, -1) {
		return "-Infinity"
	}
	if math.IsNaN(f) {
		return "NaN"
	}
	if f == 0 {
		if math.Signbit(f) {
			return "-0.0"
		}
		return "0.0"
	}
	e := strconv.FormatFloat(f, 'e', -1, 64)
	exp, _ := strconv.Atoi(e[strings.IndexByte(e, 'e')+1:])
	if exp >= -4 && exp < 16 {
		s := strconv.FormatFloat(f, 'f', -1, 64)
		if !strings.Contains(s, ".") {
			s += ".0"
		}
		return s
	}
	return e
}

func writeString(b *strings.Builder, s string, ensureASCII bool) {
	b.WriteByte('"')
	for _, r := range s {
		switch r {
		case '"':
			b.WriteString(`\"`)
		case '\\':
			b.WriteString(`\\`)
		case '\n':
			b.WriteString(`\n`)
		case '\r':
			b.WriteString(`\r`)
		case '\t':
			b.WriteString(`\t`)
		case '\b':
			b.WriteString(`\b`)
		case '\f':
			b.WriteString(`\f`)
		default:
			switch {
			case r < 0x20 || (ensureASCII && r > 0x7e):
				if r > 0xffff {
					r -= 0x10000
					fmt.Fprintf(b, `\u%04x\u%04x`, 0xd800+(r>>10), 0xdc00+(r&0x3ff))
				} else {
					fmt.Fprintf(b, `\u%04x`, r)
				}
			default:
				b.WriteRune(r)
			}
		}
	}
	b.WriteByte('"')
}

// decodeJSON parses JSON keeping number literals exact (json.Number).
func decodeJSON(data []byte) (any, error) {
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	var v any
	if err := dec.Decode(&v); err != nil {
		return nil, err
	}
	if dec.More() {
		return nil, fmt.Errorf("trailing data after JSON value")
	}
	if !intDigitsOK(v) {
		return nil, fmt.Errorf("integer literal longer than %d digits", maxIntDigits)
	}
	return v, nil
}

// intDigitsOK mirrors CPython's json.loads, which refuses integer literals
// longer than maxIntDigits digits.
func intDigitsOK(v any) bool {
	switch x := v.(type) {
	case json.Number:
		s := string(x)
		return strings.ContainsAny(s, ".eE") || len(strings.TrimLeft(s, "-")) <= maxIntDigits
	case []any:
		for _, e := range x {
			if !intDigitsOK(e) {
				return false
			}
		}
	case map[string]any:
		for _, e := range x {
			if !intDigitsOK(e) {
				return false
			}
		}
	}
	return true
}

// deepCopy returns an independent copy of a decoded JSON value.
func deepCopy(v any) any {
	switch x := v.(type) {
	case map[string]any:
		m := make(map[string]any, len(x))
		for k, e := range x {
			m[k] = deepCopy(e)
		}
		return m
	case []any:
		a := make([]any, len(x))
		for i, e := range x {
			a[i] = deepCopy(e)
		}
		return a
	}
	return v
}
