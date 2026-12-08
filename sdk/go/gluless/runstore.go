package gluless

import (
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sync"
)

// RunStore persists run state so a run that stopped for approval can resume.
// The runtime keeps transient run state, never a system of record; a durable
// workflow runtime that owns this concern plugs in behind these two methods.
// The stored form is the reference runtime's, so either runtime can read it.
type RunStore interface {
	Save(runID string, state map[string]any) error
	Load(runID string) (map[string]any, error) // nil, nil when absent
}

// MemoryRunStore keeps serialized state in memory.
type MemoryRunStore struct {
	mu   sync.Mutex
	runs map[string]string
}

// NewMemoryRunStore returns an empty in-memory store.
func NewMemoryRunStore() *MemoryRunStore { return &MemoryRunStore{runs: map[string]string{}} }

// Save serializes, so a stored run never aliases live runtime state.
func (s *MemoryRunStore) Save(runID string, state map[string]any) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.runs[runID] = canonical(state, true)
	return nil
}

// Load returns the stored state or nil.
func (s *MemoryRunStore) Load(runID string) (map[string]any, error) {
	s.mu.Lock()
	raw, ok := s.runs[runID]
	s.mu.Unlock()
	if !ok {
		return nil, nil
	}
	return loadState([]byte(raw))
}

func loadState(raw []byte) (map[string]any, error) {
	v, err := decodeJSON(raw)
	if err != nil {
		return nil, err
	}
	m, ok := v.(map[string]any)
	if !ok {
		return nil, fmt.Errorf("stored run is not an object")
	}
	return m, nil
}

var safeRunID = regexp.MustCompile(`^[A-Za-z0-9._-]{1,128}$`)

// FileRunStore keeps one JSON file per run under Root
// (default $GLULESS_HOME/runs, else ~/.gluless/runs).
type FileRunStore struct{ Root string }

// NewFileRunStore returns a store rooted at root or the default location.
func NewFileRunStore(root string) *FileRunStore {
	if root == "" {
		home := os.Getenv("GLULESS_HOME")
		if home == "" {
			if h, err := os.UserHomeDir(); err == nil {
				home = filepath.Join(h, ".gluless")
			}
		}
		root = filepath.Join(home, "runs")
	}
	return &FileRunStore{Root: root}
}

func (s *FileRunStore) path(runID string) (string, error) {
	if !safeRunID.MatchString(runID) {
		return "", fmt.Errorf("run id '%s' is not a safe file name", runID)
	}
	return filepath.Join(s.Root, runID+".json"), nil
}

// Save writes atomically: a reader never sees a half-written run.
func (s *FileRunStore) Save(runID string, state map[string]any) error {
	target, err := s.path(runID)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(s.Root, 0o700); err != nil {
		return err
	}
	tmp := target + ".tmp"
	if err := os.WriteFile(tmp, []byte(canonical(state, false)), 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, target)
}

// Load returns the stored state or nil.
func (s *FileRunStore) Load(runID string) (map[string]any, error) {
	target, err := s.path(runID)
	if err != nil {
		return nil, err
	}
	raw, err := os.ReadFile(target)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return loadState(raw)
}
