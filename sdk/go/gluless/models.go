package gluless

import (
	"encoding/json"
	"fmt"
	"strconv"
	"strings"
)

// IRVersion is the IR schema version this runtime implements. Frozen.
const IRVersion = "0.1.0"

// SideEffects are the declared side-effect classes. Never inferred.
var SideEffects = []string{
	"none", "read", "create", "update", "delete", "external_message",
	"financial", "privilege_change", "infrastructure", "unknown",
}

// UtilityTypes are the execution classes of a Utility.
var UtilityTypes = []string{"read", "mutation", "stream"}

// Transport is how a Utility is invoked.
type Transport struct {
	Type        string
	Method      string
	Path        string
	Parameters  []map[string]any
	RequestBody map[string]any // nil is null
	Responses   map[string]any
	Servers     []string
	Deprecated  bool
}

// Utility is a named, authority-bearing capability.
type Utility struct {
	ID          string
	Name        string
	Namespace   string
	Description string
	Type        string
	SideEffects string
	Transport   Transport
	Auth        []map[string]any
	Version     string
	Provenance  map[string]string
	Cost        *int64 // nil is undeclared
}

// Goal is an outcome that must become true.
type Goal struct {
	ID          string
	Expression  string
	Description *string
	Version     string
}

// Limit is an authority rule; the last match wins.
type Limit struct {
	ID            string
	ActionPattern string
	Description   *string
	Version       string
}

// EvidenceRequirement is an assertion over observed state.
type EvidenceRequirement struct {
	ID          string
	Assertion   string
	Description *string
	Version     string
}

// Contract is the root IR document.
type Contract struct {
	ID                   string
	Goals                []Goal
	Limits               []Limit
	Utilities            []Utility
	EvidenceRequirements []EvidenceRequirement
	EvidenceRequired     []string // evidence_policy.required; nil is null (every requirement)
	IRVersion            string
}

// Approval is a decision bound to one exact contract and one exact action.
type Approval struct {
	Contract string
	Action   string
	Utility  string
	Decision string // "approved" | "denied"
	Approver string
	Reason   *string
}

// Ref is '<id>@sha256:<hex>': the exact contract.
func (c *Contract) Ref() string { return c.ID + "@" + Digest(c.Model()) }

func optStr(s *string) any {
	if s == nil {
		return nil
	}
	return *s
}

func listOfMaps(ms []map[string]any) []any {
	out := make([]any, len(ms))
	for i, m := range ms {
		out[i] = m
	}
	return out
}

// Model is the full IR form with defaults filled in, as the reference
// runtime dumps it; the digest is computed over exactly this.
func (c *Contract) Model() map[string]any {
	goals := make([]any, len(c.Goals))
	for i, g := range c.Goals {
		goals[i] = map[string]any{"id": g.ID, "expression": g.Expression, "description": optStr(g.Description), "version": g.Version}
	}
	limits := make([]any, len(c.Limits))
	for i, l := range c.Limits {
		limits[i] = map[string]any{"id": l.ID, "action_pattern": l.ActionPattern, "description": optStr(l.Description), "version": l.Version}
	}
	reqs := make([]any, len(c.EvidenceRequirements))
	for i, e := range c.EvidenceRequirements {
		reqs[i] = map[string]any{"id": e.ID, "assertion": e.Assertion, "description": optStr(e.Description), "version": e.Version}
	}
	utils := make([]any, len(c.Utilities))
	for i, u := range c.Utilities {
		t := u.Transport
		var body any
		if t.RequestBody != nil {
			body = t.RequestBody
		}
		var cost any
		if u.Cost != nil {
			cost = *u.Cost
		}
		prov := make(map[string]any, len(u.Provenance))
		for k, v := range u.Provenance {
			prov[k] = v
		}
		servers := make([]any, len(t.Servers))
		for j, s := range t.Servers {
			servers[j] = s
		}
		utils[i] = map[string]any{
			"id": u.ID, "name": u.Name, "namespace": u.Namespace, "description": u.Description,
			"type": u.Type, "side_effects": u.SideEffects,
			"transport": map[string]any{
				"type": t.Type, "method": t.Method, "path": t.Path,
				"parameters": listOfMaps(t.Parameters), "request_body": body, "responses": t.Responses,
				"servers": servers, "deprecated": t.Deprecated,
			},
			"auth": listOfMaps(u.Auth), "version": u.Version, "provenance": prov, "cost": cost,
		}
	}
	var required any
	if c.EvidenceRequired != nil {
		r := make([]any, len(c.EvidenceRequired))
		for i, s := range c.EvidenceRequired {
			r[i] = s
		}
		required = r
	}
	return map[string]any{
		"id": c.ID, "goals": goals, "limits": limits, "utilities": utils,
		"evidence_requirements": reqs, "evidence_policy": map[string]any{"required": required},
		"ir_version": c.IRVersion,
	}
}

// Model is the Approval's full IR form.
func (a Approval) Model() map[string]any {
	return map[string]any{
		"contract": a.Contract, "action": a.Action, "utility": a.Utility, "decision": a.Decision,
		"approver": a.Approver, "reason": optStr(a.Reason), "ir_version": IRVersion,
	}
}

// ---------------------------------------------------------------- decoding

// decoder is the structural layer: unknown keys, required keys, JSON types,
// enums, ir_version, duplicate ids and dangling evidence references are all
// `schema` violations, reported before any semantic check.
type decoder struct{ errs []Violation }

func (d *decoder) fail(loc []string, msg string) {
	d.errs = append(d.errs, Violation{Code: "schema", Message: msg + " at " + strings.Join(loc, ".")})
}

func at(loc []string, k string) []string {
	out := make([]string, len(loc), len(loc)+1)
	copy(out, loc)
	return append(out, k)
}

func (d *decoder) object(v any, loc []string, required, optional []string) (map[string]any, bool) {
	m, ok := v.(map[string]any)
	if !ok {
		d.fail(loc, "Input should be a valid dictionary or object")
		return nil, false
	}
	known := map[string]bool{}
	for _, k := range append(append([]string{}, required...), optional...) {
		known[k] = true
	}
	for k := range m {
		if !known[k] {
			d.fail(at(loc, k), "Extra inputs are not permitted")
		}
	}
	for _, k := range required {
		if _, ok := m[k]; !ok {
			d.fail(at(loc, k), "Field required")
		}
	}
	return m, true
}

func (d *decoder) str(m map[string]any, k string, loc []string, def string) string {
	v, ok := m[k]
	if !ok {
		return def
	}
	s, ok := v.(string)
	if !ok {
		d.fail(at(loc, k), "Input should be a valid string")
	}
	return s
}

func (d *decoder) optStr(m map[string]any, k string, loc []string) *string {
	v, ok := m[k]
	if !ok || v == nil {
		return nil
	}
	s, ok := v.(string)
	if !ok {
		d.fail(at(loc, k), "Input should be a valid string")
		return nil
	}
	return &s
}

func (d *decoder) enum(m map[string]any, k string, loc []string, allowed []string) string {
	s := d.str(m, k, loc, "")
	if _, present := m[k]; !present {
		return ""
	}
	for _, a := range allowed {
		if s == a {
			return s
		}
	}
	if _, isStr := m[k].(string); isStr {
		d.fail(at(loc, k), "Input should be "+strings.Join(allowed, ", "))
	}
	return s
}

func (d *decoder) list(m map[string]any, k string, loc []string) []any {
	v, ok := m[k]
	if !ok {
		return nil
	}
	l, ok := v.([]any)
	if !ok {
		d.fail(at(loc, k), "Input should be a valid list")
		return nil
	}
	return l
}

func (d *decoder) dict(v any, loc []string) map[string]any {
	m, ok := v.(map[string]any)
	if !ok {
		d.fail(loc, "Input should be a valid dictionary")
		return nil
	}
	return m
}

func (d *decoder) dicts(m map[string]any, k string, loc []string) []map[string]any {
	out := []map[string]any{}
	for i, e := range d.list(m, k, loc) {
		if dm := d.dict(e, at(at(loc, k), strconv.Itoa(i))); dm != nil {
			out = append(out, dm)
		}
	}
	return out
}

func (d *decoder) strings(m map[string]any, k string, loc []string) []string {
	out := []string{}
	for i, e := range d.list(m, k, loc) {
		s, ok := e.(string)
		if !ok {
			d.fail(at(at(loc, k), strconv.Itoa(i)), "Input should be a valid string")
			continue
		}
		out = append(out, s)
	}
	return out
}

func (d *decoder) transport(v any, loc []string) Transport {
	m, ok := d.object(v, loc, []string{"type", "method", "path"},
		[]string{"parameters", "request_body", "responses", "servers", "deprecated"})
	if !ok {
		return Transport{}
	}
	t := Transport{
		Type:       d.str(m, "type", loc, ""),
		Method:     d.str(m, "method", loc, ""),
		Path:       d.str(m, "path", loc, ""),
		Parameters: d.dicts(m, "parameters", loc),
		Responses:  map[string]any{},
		Servers:    d.strings(m, "servers", loc),
	}
	if rb, ok := m["request_body"]; ok && rb != nil {
		t.RequestBody = d.dict(rb, at(loc, "request_body"))
	}
	if r, ok := m["responses"]; ok {
		if rm := d.dict(r, at(loc, "responses")); rm != nil {
			t.Responses = rm
		}
	}
	if dep, ok := m["deprecated"]; ok {
		b, isBool := dep.(bool)
		if !isBool {
			d.fail(at(loc, "deprecated"), "Input should be a valid boolean")
		}
		t.Deprecated = b
	}
	return t
}

func (d *decoder) utility(v any, loc []string) Utility {
	m, ok := d.object(v, loc,
		[]string{"id", "name", "namespace", "description", "type", "side_effects", "transport"},
		[]string{"auth", "version", "provenance", "cost"})
	if !ok {
		return Utility{}
	}
	u := Utility{
		ID:          d.str(m, "id", loc, ""),
		Name:        d.str(m, "name", loc, ""),
		Namespace:   d.str(m, "namespace", loc, ""),
		Description: d.str(m, "description", loc, ""),
		Type:        d.enum(m, "type", loc, UtilityTypes),
		SideEffects: d.enum(m, "side_effects", loc, SideEffects),
		Auth:        d.dicts(m, "auth", loc),
		Version:     d.str(m, "version", loc, "0.0.0"),
		Provenance:  map[string]string{},
	}
	if t, ok := m["transport"]; ok {
		u.Transport = d.transport(t, at(loc, "transport"))
	}
	if p, ok := m["provenance"]; ok {
		if pm := d.dict(p, at(loc, "provenance")); pm != nil {
			for k, pv := range pm {
				s, isStr := pv.(string)
				if !isStr {
					d.fail(at(at(loc, "provenance"), k), "Input should be a valid string")
				}
				u.Provenance[k] = s
			}
		}
	}
	if c, ok := m["cost"]; ok && c != nil {
		n, isNum := c.(json.Number)
		var i int64
		var err error = fmt.Errorf("not a number")
		if isNum {
			if i, err = n.Int64(); err != nil {
				if f, ferr := n.Float64(); ferr == nil && f == float64(int64(f)) {
					i, err = int64(f), nil
				}
			}
		}
		switch {
		case err != nil:
			d.fail(at(loc, "cost"), "Input should be a valid integer")
		case i < 0:
			d.fail(at(loc, "cost"), "Input should be greater than or equal to 0")
		default:
			u.Cost = &i
		}
	}
	return u
}

// DecodeContract parses a serialized IR document. Any structural violation
// is returned with code `schema` and no Contract.
func DecodeContract(data []byte) (*Contract, []Violation) {
	v, err := decodeJSON(data)
	if err != nil {
		return nil, []Violation{{Code: "schema", Message: "Invalid JSON: " + err.Error()}}
	}
	return ContractFromValue(v)
}

// ContractFromValue builds a Contract from an already-decoded JSON value
// (numbers as json.Number).
func ContractFromValue(v any) (*Contract, []Violation) {
	d := &decoder{}
	root := []string{}
	m, ok := d.object(v, root, []string{"id", "goals", "limits", "utilities"},
		[]string{"evidence_requirements", "evidence_policy", "ir_version"})
	if !ok {
		return nil, d.errs
	}
	c := &Contract{ID: d.str(m, "id", root, ""), IRVersion: IRVersion}
	if iv, present := m["ir_version"]; present {
		if s, isStr := iv.(string); !isStr || s != IRVersion {
			d.fail([]string{"ir_version"}, "Input should be '"+IRVersion+"'")
		}
	}
	for i, g := range d.list(m, "goals", root) {
		loc := []string{"goals", strconv.Itoa(i)}
		if gm, ok := d.object(g, loc, []string{"id", "expression"}, []string{"description", "version"}); ok {
			c.Goals = append(c.Goals, Goal{d.str(gm, "id", loc, ""), d.str(gm, "expression", loc, ""), d.optStr(gm, "description", loc), d.str(gm, "version", loc, "1.0.0")})
		}
	}
	for i, l := range d.list(m, "limits", root) {
		loc := []string{"limits", strconv.Itoa(i)}
		if lm, ok := d.object(l, loc, []string{"id", "action_pattern"}, []string{"description", "version"}); ok {
			c.Limits = append(c.Limits, Limit{d.str(lm, "id", loc, ""), d.str(lm, "action_pattern", loc, ""), d.optStr(lm, "description", loc), d.str(lm, "version", loc, "1.0.0")})
		}
	}
	for i, u := range d.list(m, "utilities", root) {
		c.Utilities = append(c.Utilities, d.utility(u, []string{"utilities", strconv.Itoa(i)}))
	}
	for i, e := range d.list(m, "evidence_requirements", root) {
		loc := []string{"evidence_requirements", strconv.Itoa(i)}
		if em, ok := d.object(e, loc, []string{"id", "assertion"}, []string{"description", "version"}); ok {
			c.EvidenceRequirements = append(c.EvidenceRequirements, EvidenceRequirement{d.str(em, "id", loc, ""), d.str(em, "assertion", loc, ""), d.optStr(em, "description", loc), d.str(em, "version", loc, "1.0.0")})
		}
	}
	if ep, present := m["evidence_policy"]; present {
		loc := []string{"evidence_policy"}
		if pm, ok := d.object(ep, loc, nil, []string{"required"}); ok {
			if r, has := pm["required"]; has && r != nil {
				c.EvidenceRequired = d.strings(pm, "required", loc)
			}
		}
	}
	if len(d.errs) > 0 {
		return nil, d.errs
	}
	// Model-level checks run only on a structurally valid document.
	dup := func(kind string, ids []string) {
		seen := map[string]bool{}
		for _, id := range ids {
			if seen[id] {
				d.fail(nil, fmt.Sprintf("Value error, duplicate %s id '%s'", kind, id))
				return
			}
			seen[id] = true
		}
	}
	var uids, gids, lids, eids []string
	for _, u := range c.Utilities {
		uids = append(uids, u.ID)
	}
	for _, g := range c.Goals {
		gids = append(gids, g.ID)
	}
	for _, l := range c.Limits {
		lids = append(lids, l.ID)
	}
	declared := map[string]bool{}
	for _, e := range c.EvidenceRequirements {
		eids = append(eids, e.ID)
		declared[e.ID] = true
	}
	dup("utility", uids)
	dup("goal", gids)
	dup("limit", lids)
	dup("evidence requirement", eids)
	if len(d.errs) == 0 {
		var unknown []string
		for _, r := range c.EvidenceRequired {
			if !declared[r] {
				unknown = append(unknown, r)
			}
		}
		if len(unknown) > 0 {
			d.fail(nil, fmt.Sprintf("Value error, evidence_policy.required names undeclared requirement(s) %v", unknown))
		}
	}
	if len(d.errs) > 0 {
		return nil, d.errs
	}
	return c, nil
}
