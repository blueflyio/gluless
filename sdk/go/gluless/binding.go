package gluless

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"sort"
	"strings"
	"time"
	"unicode/utf8"
)

// DefaultTimeout bounds every request.
const DefaultTimeout = 30 * time.Second

// invocationResult is one wire call: status, parsed body, or an error.
type invocationResult struct {
	status int
	body   any
	err    string
}

// httpBinding executes an `openapi` Utility over HTTP.
//
// Path parameters are percent-encoded (no traversal), only declared body
// properties are sent, header values (auth) are never recorded, and every
// request has a timeout.
type httpBinding struct {
	server      string
	method      string
	path        string
	parameters  []map[string]any
	requestBody map[string]any
	responses   map[string]any
	headers     map[string]string
	timeout     time.Duration
	client      *http.Client
}

// pyStr renders an input the way the reference runtime's str() does.
func pyStr(v any) string {
	switch x := v.(type) {
	case string:
		return x
	case nil:
		return "None"
	case bool:
		if x {
			return "True"
		}
		return "False"
	case json.Number:
		return pyNumber(x)
	}
	return canonical(v, false)
}

func paramNames(params []map[string]any, in string) map[string]bool {
	out := map[string]bool{}
	for _, p := range params {
		if p["in"] == in {
			if n, ok := p["name"].(string); ok {
				out[n] = true
			}
		}
	}
	return out
}

func (b *httpBinding) build(ctx context.Context, inputs map[string]any) (*http.Request, error) {
	u, err := url.Parse(b.server)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") {
		return nil, fmt.Errorf("Refused server %q: only http and https are executed", b.server)
	}
	pathNames, queryNames := paramNames(b.parameters, "path"), paramNames(b.parameters, "query")
	var missingNames []string
	for n := range pathNames {
		if _, ok := inputs[n]; !ok {
			missingNames = append(missingNames, n)
		}
	}
	if len(missingNames) > 0 {
		sort.Strings(missingNames)
		return nil, fmt.Errorf("Missing path parameter(s) %v for %s %s", missingNames, b.method, b.path)
	}
	names := make([]string, 0, len(inputs))
	for n := range inputs {
		names = append(names, n)
	}
	sort.Strings(names)
	urlPath := b.path
	query := url.Values{}
	for _, n := range names {
		if pathNames[n] {
			escaped := strings.ReplaceAll(url.QueryEscape(pyStr(inputs[n])), "+", "%20")
			urlPath = strings.ReplaceAll(urlPath, "{"+n+"}", escaped)
		} else if queryNames[n] {
			query.Set(n, pyStr(inputs[n]))
		}
	}
	target := strings.TrimRight(b.server, "/") + urlPath
	if len(query) > 0 {
		target += "?" + query.Encode()
	}
	method := strings.ToUpper(b.method)
	var body io.Reader
	if method == "POST" || method == "PUT" || method == "PATCH" {
		payload := map[string]any{}
		props, declared := b.requestBody["properties"].(map[string]any)
		for _, n := range names {
			if declared {
				if _, ok := props[n]; ok {
					payload[n] = inputs[n]
				}
			} else if !pathNames[n] && !queryNames[n] {
				payload[n] = inputs[n]
			}
		}
		body = strings.NewReader(canonical(payload, false))
	}
	req, err := http.NewRequestWithContext(ctx, method, target, body)
	if err != nil {
		return nil, err
	}
	for k, v := range b.headers {
		req.Header.Set(k, v)
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	return req, nil
}

func parseBody(raw []byte) any {
	if len(raw) == 0 {
		return nil
	}
	if v, err := decodeJSON(raw); err == nil {
		return v
	}
	if !utf8.Valid(raw) {
		return string(bytes.ToValidUTF8(raw, []byte("�")))
	}
	return string(raw)
}

func (b *httpBinding) execute(inputs map[string]any) invocationResult {
	ctx, cancel := context.WithTimeout(context.Background(), b.timeout)
	defer cancel()
	req, err := b.build(ctx, inputs)
	if err != nil {
		return invocationResult{err: err.Error()}
	}
	client := b.client
	if client == nil {
		client = http.DefaultClient
	}
	resp, err := client.Do(req)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) {
			return invocationResult{err: fmt.Sprintf("timeout after %s", b.timeout)}
		}
		return invocationResult{err: "transport error: " + err.Error()}
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		return invocationResult{status: resp.StatusCode, err: "transport error: " + err.Error()}
	}
	res := invocationResult{status: resp.StatusCode, body: parseBody(raw)}
	if resp.StatusCode < 200 || resp.StatusCode > 299 {
		res.err = fmt.Sprintf("HTTP %d: %s", resp.StatusCode, http.StatusText(resp.StatusCode))
	}
	return res
}

// resolve binds a Utility to an executable binding. Only the `openapi`
// family is executable in this runtime; any other family is refused before
// any I/O rather than sent as something it is not.
func resolveBinding(u *Utility, opt *Options) (*httpBinding, error) {
	t := u.Transport
	if t.Type != "openapi" {
		return nil, fmt.Errorf("No executable binding for transport '%s' (utility %s)", t.Type, u.ID)
	}
	server := strings.TrimRight(opt.ServerURL, "/")
	if server == "" && len(t.Servers) > 0 {
		server = t.Servers[0]
	}
	if server == "" {
		return nil, fmt.Errorf("No server URL for utility %s: pass ServerURL or declare servers in the source", u.ID)
	}
	timeout := opt.Timeout
	if timeout <= 0 {
		timeout = DefaultTimeout
	}
	return &httpBinding{
		server: server, method: t.Method, path: t.Path, parameters: t.Parameters,
		requestBody: t.RequestBody, responses: t.Responses, headers: opt.Headers,
		timeout: timeout, client: opt.HTTPClient,
	}, nil
}
