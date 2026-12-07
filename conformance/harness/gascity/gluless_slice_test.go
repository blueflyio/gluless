package api

// GluLess G1 vertical slice harness. Copied into a gascity checkout at the
// pinned commit (internal/api/) by .github/workflows/g1-gascity-slice.yml.
// Serves the real supervisor mux and handlers over a real socket, backed by
// the package's in-memory fake state, until GLULESS_SLICE_STOP appears.

import (
	"fmt"
	"net"
	"net/http"
	"os"
	"testing"
	"time"
)

func TestGlulessSliceServe(t *testing.T) {
	addrFile := os.Getenv("GLULESS_SLICE_ADDR")
	if addrFile == "" {
		t.Skip("GLULESS_SLICE_ADDR not set")
	}
	fs := newSessionFakeState(t)
	info := createTestSession(t, fs.cityBeadStore, fs.sp, "slice-target")
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	sm := NewSupervisorMux(&stateCityResolver{state: fs}, nil, false, "test", "", time.Now())
	sm.WithAllowedHosts([]string{ln.Addr().String(), "127.0.0.1"})
	srv := &http.Server{Handler: sm.Handler()}
	go srv.Serve(ln) //nolint:errcheck
	os.WriteFile(addrFile, []byte(fmt.Sprintf("%s %s %s", ln.Addr().String(), fs.CityName(), info.ID)), 0o600) //nolint:errcheck
	stop := os.Getenv("GLULESS_SLICE_STOP")
	for i := 0; i < 1200; i++ {
		if _, err := os.Stat(stop); err == nil {
			break
		}
		time.Sleep(500 * time.Millisecond)
	}
	srv.Close() //nolint:errcheck
}
