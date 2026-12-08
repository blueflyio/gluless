package gluless

import (
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestOnlyHTTPAndHTTPSServersAreExecuted(t *testing.T) {
	for _, server := range []string{"file:///etc", "ftp://example.org", "data:text/plain,x"} {
		b := &httpBinding{server: server, method: "GET", path: "/passwd", timeout: DefaultTimeout}
		res := b.execute(map[string]any{})
		if res.status != 0 || !strings.Contains(res.err, "only http and https") || res.body != nil {
			t.Errorf("%s: got %+v", server, res)
		}
	}
}

func TestPathParametersAreEncodedAndOnlyDeclaredBodySent(t *testing.T) {
	var gotPath, gotBody, gotQuery string
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath, gotQuery = r.URL.EscapedPath(), r.URL.RawQuery
		raw, _ := io.ReadAll(r.Body)
		gotBody = string(raw)
		_, _ = io.WriteString(w, `{"ok": true}`)
	}))
	defer ts.Close()
	b := &httpBinding{
		server: ts.URL, method: "POST", path: "/city/{name}/sessions", timeout: DefaultTimeout,
		parameters:  []map[string]any{{"name": "name", "in": "path"}, {"name": "limit", "in": "query"}},
		requestBody: map[string]any{"properties": map[string]any{"title": map[string]any{"type": "string"}}},
	}
	res := b.execute(map[string]any{"name": "../etc passwd", "limit": "2", "title": "t", "secret": "s"})
	if res.err != "" || res.status != 200 {
		t.Fatalf("got %+v", res)
	}
	if gotPath != "/city/..%2Fetc%20passwd/sessions" {
		t.Errorf("path %s", gotPath)
	}
	if gotQuery != "limit=2" {
		t.Errorf("query %s", gotQuery)
	}
	if gotBody != `{"title": "t"}` {
		t.Errorf("body %s", gotBody)
	}
}

func TestNonOpenAPIFamilyIsRefusedBeforeAnyCall(t *testing.T) {
	u := &Utility{ID: "Ops.tools.x", Transport: Transport{Type: "mcp", Method: "tools/call", Servers: []string{"http://127.0.0.1:1"}}}
	if _, err := resolveBinding(u, &Options{}); err == nil || !strings.Contains(err.Error(), "No executable binding") {
		t.Fatalf("got %v", err)
	}
}
