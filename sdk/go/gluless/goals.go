package gluless

import (
	"fmt"
	"strings"
)

// The goal language: deterministic predicates over observed state.
//
//	conj   pred (("and" | newline) pred)*
//	pred   path OP literal       ==  !=  <  <=  >  >=
//	     | exists path           the path resolves (value may be null)
//	     | path observed         evidence spelling of exists
//	     | path valid            <path>.valid is exactly true
//	     | all path: pred        <path> is a NON-EMPTY list; pred holds for every element
//	literal  number | "string" | 'string' | true | false | null | bareword
//
// No coercion: a number equals only a number, a boolean only a boolean, a
// string only a string; ordering compares numbers only. A path that does not
// resolve makes its predicate false, including !=.

// GoalSyntaxError is an expression outside the goal language.
type GoalSyntaxError struct{ msg string }

func (e *GoalSyntaxError) Error() string { return e.msg }

type predKind int

const (
	predCompare predKind = iota
	predExists
	predValid
	predAll
)

type literal struct {
	kind string // "number" | "string" | "bool" | "null"
	num  pyNum
	str  string
	b    bool
}

type pred struct {
	kind  predKind
	path  []string
	op    string
	lit   literal
	inner *pred
}

var segKeywords = []string{"and", "exists", "all", "observed", "valid", "true", "false", "null"}
var barewordKeywords = []string{"and", "true", "false", "null"}

type goalParser struct {
	s   string
	pos int
}

func isWord(c byte) bool {
	return c == '_' || ('0' <= c && c <= '9') || ('a' <= c && c <= 'z') || ('A' <= c && c <= 'Z')
}

func isIdentStart(c byte) bool {
	return c == '_' || ('a' <= c && c <= 'z') || ('A' <= c && c <= 'Z')
}

func (p *goalParser) ws() {
	for p.pos < len(p.s) && (p.s[p.pos] == ' ' || p.s[p.pos] == '\t') {
		p.pos++
	}
}

// keywordAt reports whether kw starts at pos and is followed by a word boundary.
func (p *goalParser) keywordAt(pos int, kw string) bool {
	if !strings.HasPrefix(p.s[pos:], kw) {
		return false
	}
	end := pos + len(kw)
	return end == len(p.s) || !isWord(p.s[end])
}

func (p *goalParser) startsKeyword(pos int, kws []string) bool {
	for _, kw := range kws {
		if p.keywordAt(pos, kw) {
			return true
		}
	}
	return false
}

// newline consumes one \r?\n (with surrounding blanks) and reports it.
func (p *goalParser) newline() bool {
	save := p.pos
	p.ws()
	if strings.HasPrefix(p.s[p.pos:], "\r\n") {
		p.pos += 2
		return true
	}
	if p.pos < len(p.s) && p.s[p.pos] == '\n' {
		p.pos++
		return true
	}
	p.pos = save
	return false
}

func (p *goalParser) errorf() error {
	return &GoalSyntaxError{fmt.Sprintf("not in the goal language: %q", p.s)}
}

func (p *goalParser) seg() (string, bool) {
	p.ws()
	start := p.pos
	if start >= len(p.s) || !isIdentStart(p.s[start]) || p.startsKeyword(start, segKeywords) {
		return "", false
	}
	end := start + 1
	for end < len(p.s) && (isWord(p.s[end]) || p.s[end] == '-') {
		end++
	}
	p.pos = end
	return p.s[start:end], true
}

func (p *goalParser) path() ([]string, error) {
	first, ok := p.seg()
	if !ok {
		return nil, p.errorf()
	}
	parts := []string{first}
	for {
		save := p.pos
		p.ws()
		if p.pos < len(p.s) && p.s[p.pos] == '.' {
			p.pos++
			next, ok := p.seg()
			if !ok {
				return nil, p.errorf()
			}
			parts = append(parts, next)
			continue
		}
		p.pos = save
		return parts, nil
	}
}

func (p *goalParser) number() (pyNum, bool) {
	start, i := p.pos, p.pos
	if i < len(p.s) && (p.s[i] == '+' || p.s[i] == '-') {
		i++
	}
	digits := func() int {
		n := 0
		for i < len(p.s) && '0' <= p.s[i] && p.s[i] <= '9' {
			i++
			n++
		}
		return n
	}
	intDigits := digits()
	frac := false
	if i < len(p.s) && p.s[i] == '.' {
		save := i
		i++
		if digits() == 0 && intDigits == 0 {
			i = save
		} else {
			frac = true
		}
	}
	if intDigits == 0 && !frac {
		return pyNum{}, false
	}
	if i < len(p.s) && (p.s[i] == 'e' || p.s[i] == 'E') {
		save := i
		i++
		if i < len(p.s) && (p.s[i] == '+' || p.s[i] == '-') {
			i++
		}
		if digits() == 0 {
			i = save
		}
	}
	n, ok := parsePyNum(p.s[start:i])
	if !ok {
		return pyNum{}, false
	}
	p.pos = i
	return n, true
}

func (p *goalParser) literal() (literal, error) {
	p.ws()
	if p.pos >= len(p.s) {
		return literal{}, p.errorf()
	}
	c := p.s[p.pos]
	switch {
	case c == '"' || c == '\'':
		end := strings.IndexAny(p.s[p.pos+1:], string(c)+"\n")
		if end < 0 || p.s[p.pos+1+end] != c {
			return literal{}, p.errorf()
		}
		s := p.s[p.pos+1 : p.pos+1+end]
		p.pos += end + 2
		return literal{kind: "string", str: s}, nil
	case p.keywordAt(p.pos, "true"):
		p.pos += 4
		return literal{kind: "bool", b: true}, nil
	case p.keywordAt(p.pos, "false"):
		p.pos += 5
		return literal{kind: "bool", b: false}, nil
	case p.keywordAt(p.pos, "null"):
		p.pos += 4
		return literal{kind: "null"}, nil
	case isIdentStart(c):
		if p.startsKeyword(p.pos, barewordKeywords) {
			return literal{}, p.errorf()
		}
		end := p.pos + 1
		for end < len(p.s) && (isWord(p.s[end]) || p.s[end] == '.' || p.s[end] == '-') {
			end++
		}
		s := p.s[p.pos:end]
		p.pos = end
		return literal{kind: "string", str: s}, nil
	}
	if n, ok := p.number(); ok {
		return literal{kind: "number", num: n}, nil
	}
	return literal{}, p.errorf()
}

var goalOps = []string{"==", "!=", "<=", ">=", "<", ">"}

func (p *goalParser) pred() (*pred, error) {
	p.ws()
	if p.keywordAt(p.pos, "exists") {
		p.pos += len("exists")
		path, err := p.path()
		if err != nil {
			return nil, err
		}
		return &pred{kind: predExists, path: path}, nil
	}
	if p.keywordAt(p.pos, "all") {
		p.pos += len("all")
		path, err := p.path()
		if err != nil {
			return nil, err
		}
		p.ws()
		if p.pos >= len(p.s) || p.s[p.pos] != ':' {
			return nil, p.errorf()
		}
		p.pos++
		inner, err := p.pred()
		if err != nil {
			return nil, err
		}
		return &pred{kind: predAll, path: path, inner: inner}, nil
	}
	path, err := p.path()
	if err != nil {
		return nil, err
	}
	p.ws()
	for _, op := range goalOps {
		if strings.HasPrefix(p.s[p.pos:], op) {
			p.pos += len(op)
			lit, err := p.literal()
			if err != nil {
				return nil, err
			}
			return &pred{kind: predCompare, path: path, op: op, lit: lit}, nil
		}
	}
	if p.keywordAt(p.pos, "observed") {
		p.pos += len("observed")
		return &pred{kind: predExists, path: path}, nil
	}
	if p.keywordAt(p.pos, "valid") {
		p.pos += len("valid")
		return &pred{kind: predValid, path: path}, nil
	}
	return nil, p.errorf()
}

func (p *goalParser) atEnd() bool {
	save := p.pos
	for p.newline() {
	}
	p.ws()
	if p.pos == len(p.s) {
		return true
	}
	p.pos = save
	return false
}

const unprovenPrefix = "unproven "

// IsUnprovenGoal: a goal written `unproven <expr>` is a marker; it parses and
// evaluates like <expr> but the contract may not run autonomously.
func IsUnprovenGoal(expression string) bool {
	return hasASCIIPrefixFold(strings.TrimLeft(expression, " \t\r\n"), unprovenPrefix)
}

func stripUnproven(expression string) string {
	if IsUnprovenGoal(expression) {
		return strings.TrimLeft(expression, " \t\r\n")[len(unprovenPrefix):]
	}
	return expression
}

// ParseGoal parses an expression into a conjunction of predicates.
func ParseGoal(expression string) ([]*pred, error) {
	if strings.TrimSpace(expression) == "" {
		return nil, &GoalSyntaxError{"empty expression"}
	}
	expression = stripUnproven(expression)
	if strings.TrimSpace(expression) == "" {
		return nil, &GoalSyntaxError{"empty expression after unproven marker"}
	}
	p := &goalParser{s: expression}
	for p.newline() {
	}
	var preds []*pred
	for {
		pr, err := p.pred()
		if err != nil {
			return nil, err
		}
		preds = append(preds, pr)
		if p.atEnd() {
			return preds, nil
		}
		sep := false
		for p.newline() {
			sep = true
		}
		p.ws()
		if p.keywordAt(p.pos, "and") && (p.pos == 0 || !isWord(p.s[p.pos-1])) {
			p.pos += len("and")
			sep = true
			for p.newline() {
			}
		}
		if !sep {
			return nil, p.errorf()
		}
	}
}

type missingT struct{}

var missing = missingT{}

func resolvePath(state any, path []string) any {
	v := state
	for _, part := range path {
		m, ok := v.(map[string]any)
		if !ok {
			return missing
		}
		if v, ok = m[part]; !ok {
			return missing
		}
	}
	return v
}

func isMissing(v any) bool {
	_, ok := v.(missingT)
	return ok
}

func litEqual(v any, l literal) bool {
	switch l.kind {
	case "null":
		return v == nil
	case "bool":
		b, ok := v.(bool)
		return ok && b == l.b
	case "number":
		n, ok := toPyNum(v)
		return ok && pyEqual(n, l.num)
	}
	s, ok := v.(string)
	return ok && s == l.str
}

func holds(pr *pred, state any) bool {
	switch pr.kind {
	case predExists:
		return !isMissing(resolvePath(state, pr.path))
	case predValid:
		if isMissing(resolvePath(state, pr.path)) {
			return false
		}
		b, ok := resolvePath(state, append(append([]string{}, pr.path...), "valid")).(bool)
		return ok && b
	case predAll:
		items, ok := resolvePath(state, pr.path).([]any)
		if !ok || len(items) == 0 {
			return false
		}
		for _, it := range items {
			if !holds(pr.inner, it) {
				return false
			}
		}
		return true
	}
	v := resolvePath(state, pr.path)
	if isMissing(v) {
		return false
	}
	switch pr.op {
	case "==":
		return litEqual(v, pr.lit)
	case "!=":
		return !litEqual(v, pr.lit)
	}
	n, ok := toPyNum(v)
	if !ok || pr.lit.kind != "number" {
		return false
	}
	c, ordered := pyCompare(n, pr.lit.num)
	if !ordered {
		return false
	}
	switch pr.op {
	case "<":
		return c < 0
	case "<=":
		return c <= 0
	case ">":
		return c > 0
	}
	return c >= 0
}

// EvaluateGoal is true only when every predicate holds.
func EvaluateGoal(expression string, state any) (bool, error) {
	preds, err := ParseGoal(expression)
	if err != nil {
		return false, err
	}
	for _, pr := range preds {
		if !holds(pr, state) {
			return false, nil
		}
	}
	return true, nil
}
