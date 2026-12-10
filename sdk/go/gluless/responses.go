package gluless

import (
	"errors"
	"fmt"
	"sort"
	"strconv"
	"strings"

	"github.com/santhosh-tekuri/jsonschema/v6"
	"golang.org/x/text/language"
	"golang.org/x/text/message"
)

// ResponseCheck is the result of enforcing transport.responses on one reply.
//
// A response whose status was not declared, or whose body does not validate
// against the declared schema, is a failed invocation: its body never reaches
// world state. Validation is JSON Schema Draft 2020-12 (the OpenAPI 3.1
// dialect) by an upstream validator; the one OpenAPI 3.0 keyword that changes
// validity, `nullable`, is translated; an unresolvable $ref fails closed.
type ResponseCheck struct {
	Valid   bool
	Status  int
	Matched *string // the responses key that applied: "200", "2XX", "default"
	Errors  []string
	// SchemaChecked is true only when a declared content schema was applied to
	// the body. A status declared with no schema is valid but evidence of nothing.
	SchemaChecked bool
}

func selectResponse(responses map[string]any, status int) (string, any, bool) {
	keys := map[string]string{}
	for k := range responses {
		keys[strings.ToUpper(k)] = k
	}
	for _, cand := range []string{strconv.Itoa(status), fmt.Sprintf("%dXX", status/100), "DEFAULT"} {
		if k, ok := keys[cand]; ok {
			return k, responses[k], true
		}
	}
	return "", nil, false
}

func translateNullable(schema any) any {
	switch s := schema.(type) {
	case []any:
		out := make([]any, len(s))
		for i, e := range s {
			out[i] = translateNullable(e)
		}
		return out
	case map[string]any:
		out := map[string]any{}
		for k, v := range s {
			if k != "nullable" {
				out[k] = translateNullable(v)
			}
		}
		if n, ok := s["nullable"].(bool); ok && n {
			switch t := out["type"].(type) {
			case string:
				out["type"] = []any{t, "null"}
			case []any:
				has := false
				for _, e := range t {
					if e == "null" {
						has = true
					}
				}
				if !has {
					out["type"] = append(append([]any{}, t...), "null")
				}
			case nil:
				out = map[string]any{"anyOf": []any{out, map[string]any{"type": "null"}}}
			}
		}
		return out
	}
	return schema
}

// CheckResponse validates one reply against declared responses.
func CheckResponse(responses map[string]any, status int, body any) ResponseCheck {
	if len(responses) == 0 {
		return ResponseCheck{Status: status, Errors: []string{"no responses declared for this utility"}}
	}
	key, schema, ok := selectResponse(responses, status)
	if !ok {
		return ResponseCheck{Status: status, Errors: []string{fmt.Sprintf("status %d is not a declared response", status)}}
	}
	if schema == nil {
		return ResponseCheck{Valid: true, Status: status, Matched: &key}
	}
	const loc = "urn:gluless:response"
	c := jsonschema.NewCompiler()
	c.DefaultDraft(jsonschema.Draft2020)
	c.UseLoader(jsonschema.SchemeURLLoader{}) // no $ref is ever fetched: fail closed
	var compiled *jsonschema.Schema
	err := c.AddResource(loc, translateNullable(schema))
	if err == nil {
		compiled, err = c.Compile(loc)
	}
	if err != nil {
		return ResponseCheck{Status: status, Matched: &key, Errors: []string{fmt.Sprintf("declared schema is not usable: %T", err)}}
	}
	if err := compiled.Validate(body); err != nil {
		var ve *jsonschema.ValidationError
		if !errors.As(err, &ve) {
			return ResponseCheck{Status: status, Matched: &key, Errors: []string{err.Error()}}
		}
		printer := message.NewPrinter(language.English)
		var msgs []string
		var walk func(*jsonschema.ValidationError)
		walk = func(e *jsonschema.ValidationError) {
			if len(e.Causes) == 0 {
				where := strings.Join(e.InstanceLocation, "/")
				if where == "" {
					where = "<body>"
				}
				msgs = append(msgs, where+": "+e.ErrorKind.LocalizedString(printer))
			}
			for _, c := range e.Causes {
				walk(c)
			}
		}
		walk(ve)
		sort.Strings(msgs)
		if len(msgs) > 10 {
			msgs = msgs[:10]
		}
		return ResponseCheck{Status: status, Matched: &key, Errors: msgs, SchemaChecked: true}
	}
	return ResponseCheck{Valid: true, Status: status, Matched: &key, SchemaChecked: true}
}
