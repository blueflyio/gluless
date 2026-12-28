package gluless

// Composition by Reference: IR 0.2 composition documents resolved into IR 0.1
// contracts. Mirrors sdk/python/gluless/compose.py: a ref
// "<kind>://<name>@sha256:<hex>" is replaced by the node it names, taken from
// the document's own "definitions" or from a content-addressed store
// (<hex>.json), and the node's canonical digest must equal the hex or
// resolution fails closed. The result is an ordinary IR 0.1 Contract whose
// digest is computed over resolved content.

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

const CompositionVersion = "0.2.0"

var refRe = regexp.MustCompile(`^(goal|limit|utility|evidence_requirement)://[A-Za-z0-9][A-Za-z0-9._-]*@sha256:([0-9a-f]{64})$`)

// ResolutionError is returned when a ref cannot be resolved or its content does not match its digest.
// Code is stable within composition 0.2: malformed, not_found, kind_mismatch, digest_mismatch, invalid_node.
type ResolutionError struct {
	Code string
	Msg  string
}

func (e *ResolutionError) Error() string { return e.Msg }

func rerr(code, msg string) *ResolutionError { return &ResolutionError{Code: code, Msg: msg} }

var kindList = map[string]string{"goal": "goals", "limit": "limits", "utility": "utilities", "evidence_requirement": "evidence_requirements"}

type pendingRef struct {
	list  string
	index int
	ref   string
	hex   string
}

// ResolveCompositionValue resolves an already-decoded composition document.
func ResolveCompositionValue(v any, store string) (*Contract, []string, error) {
	return resolveValue(v, store)
}

// ResolveComposition resolves a composition 0.2 document (JSON bytes) into an
// IR 0.1 Contract. store may be "" when every ref is defined inline. Returns
// the contract, the refs resolved in document order, and the first error.
func ResolveComposition(data []byte, store string) (*Contract, []string, error) {
	v, err := decodeJSON(data)
	if err != nil {
		return nil, nil, rerr("malformed", "document is not JSON: "+err.Error())
	}
	return resolveValue(v, store)
}

func resolveValue(v any, store string) (*Contract, []string, error) {
	doc, ok := v.(map[string]any)
	if !ok {
		return nil, nil, rerr("malformed", "document is not an object")
	}
	for k := range doc {
		switch k {
		case "composition_version", "id", "goals", "limits", "utilities", "evidence_requirements", "evidence_policy", "definitions":
		default:
			return nil, nil, rerr("malformed", "unknown key in composition document: "+k)
		}
	}
	if cv, present := doc["composition_version"]; present {
		if s, isStr := cv.(string); !isStr || s != CompositionVersion {
			return nil, nil, rerr("malformed", "composition_version must be '"+CompositionVersion+"'")
		}
	}
	definitions := map[string]any{}
	if d, present := doc["definitions"]; present {
		dm, isMap := d.(map[string]any)
		if !isMap {
			return nil, nil, rerr("malformed", "definitions must be an object")
		}
		for k, node := range dm {
			if !refRe.MatchString(k) {
				return nil, nil, rerr("malformed", "definitions key is not a ref: "+k)
			}
			definitions[k] = node
		}
	}

	contract := map[string]any{"id": doc["id"]}
	if ep, present := doc["evidence_policy"]; present {
		contract["evidence_policy"] = ep
	}
	var pending []pendingRef
	var resolved []string
	for kind, list := range kindList {
		raw, present := doc[list]
		if !present {
			if list == "evidence_requirements" {
				continue
			}
			return nil, nil, rerr("malformed", "missing "+list)
		}
		items, isList := raw.([]any)
		if !isList {
			return nil, nil, rerr("malformed", list+" must be a list")
		}
		out := make([]any, len(items))
		for i, item := range items {
			m, isMap := item.(map[string]any)
			refVal, hasRef := m["ref"]
			if !isMap || !hasRef {
				out[i] = item
				continue
			}
			ref, _ := refVal.(string)
			match := refRe.FindStringSubmatch(ref)
			if len(m) != 1 || match == nil {
				return nil, nil, rerr("malformed", fmt.Sprintf("%s[%d]: malformed ref", list, i))
			}
			if match[1] != kind {
				return nil, nil, rerr("kind_mismatch", ref+": a "+match[1]+" ref cannot appear in "+list)
			}
			node, err := lookupRef(ref, match[2], definitions, store)
			if err != nil {
				return nil, nil, err
			}
			out[i] = node
			pending = append(pending, pendingRef{list, i, ref, match[2]})
			resolved = append(resolved, ref)
		}
		contract[list] = out
	}

	c, violations := ContractFromValue(contract)
	if len(violations) > 0 {
		return nil, nil, rerr("invalid_node", "resolved content is not valid IR 0.1: "+violations[0].Message)
	}
	model := c.Model()
	for _, p := range pending {
		nodes := model[p.list].([]any)
		if got := Digest(nodes[p.index]); got != "sha256:"+p.hex {
			return nil, nil, rerr("digest_mismatch", p.ref+": content digest "+got+" does not match the ref")
		}
	}
	// document order: goals, limits, utilities, evidence_requirements
	ordered := make([]string, 0, len(resolved))
	for _, list := range []string{"goals", "limits", "utilities", "evidence_requirements"} {
		for _, p := range pending {
			if p.list == list {
				ordered = append(ordered, p.ref)
			}
		}
	}
	return c, ordered, nil
}

func lookupRef(ref, hex string, definitions map[string]any, store string) (any, error) {
	if node, ok := definitions[ref]; ok {
		return node, nil
	}
	if store != "" {
		path := filepath.Join(store, hex+".json")
		data, err := os.ReadFile(path)
		if err == nil {
			v, derr := decodeJSON(data)
			if derr != nil {
				return nil, rerr("invalid_node", ref+": store file is not JSON")
			}
			if _, isMap := v.(map[string]any); !isMap {
				return nil, rerr("invalid_node", ref+": store file is not an object")
			}
			return v, nil
		}
		if !errors.Is(err, os.ErrNotExist) {
			return nil, rerr("invalid_node", ref+": "+err.Error())
		}
	}
	msg := ref + ": not found in definitions"
	if store != "" {
		msg += " or store " + store
	}
	return nil, rerr("not_found", msg)
}

// NodeRef returns "<kind>://<name>@<digest>" for a canonical node model.
func NodeRef(kind, name string, nodeModel map[string]any) string {
	return kind + "://" + name + "@" + Digest(nodeModel)
}

// PublishNode writes a canonical node into the store under its digest and returns its ref.
func PublishNode(kind, name string, nodeModel map[string]any, store string) (string, string, error) {
	if _, ok := kindList[kind]; !ok {
		return "", "", rerr("malformed", "unknown kind "+kind)
	}
	ref := NodeRef(kind, name, nodeModel)
	if err := os.MkdirAll(store, 0o755); err != nil {
		return "", "", err
	}
	hex := strings.TrimPrefix(Digest(nodeModel), "sha256:")
	path := filepath.Join(store, hex+".json")
	if err := os.WriteFile(path, []byte(canonical(nodeModel, true)+"\n"), 0o644); err != nil {
		return "", "", err
	}
	return ref, path, nil
}
