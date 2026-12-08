package gluless

import (
	"crypto/sha256"
	"encoding/hex"
	"time"
)

// Evidence is a content-addressed claim: SHA-256 over the canonical
// (key-sorted) serialization of kind, claim, source and provenance. An
// integrity digest, not a signature; signing belongs to an external store.
type Evidence struct {
	ID         string            `json:"id"`
	Kind       string            `json:"kind"`
	Claim      map[string]any    `json:"claim"`
	Source     map[string]any    `json:"source"`
	ObservedAt string            `json:"observed_at"`
	Digest     string            `json:"digest"`
	Provenance map[string]string `json:"provenance"`
}

func buildEvidence(kind string, claim map[string]any, utility, runID, contractID, contractRef string) Evidence {
	source := map[string]any{"utility": utility}
	prov := map[string]string{"run": runID, "contract": contractID}
	if contractRef != "" {
		prov["contract_ref"] = contractRef
	}
	sum := sha256.Sum256([]byte(canonical(map[string]any{
		"kind": kind, "claim": claim, "source": source, "provenance": prov,
	}, false)))
	digest := hex.EncodeToString(sum[:])
	return Evidence{
		ID: "evidence:" + digest[:16], Kind: kind, Claim: claim, Source: source,
		ObservedAt: time.Now().UTC().Format("2006-01-02T15:04:05Z"), Digest: digest, Provenance: prov,
	}
}

func (e Evidence) model() map[string]any {
	prov := map[string]any{}
	for k, v := range e.Provenance {
		prov[k] = v
	}
	return map[string]any{
		"id": e.ID, "kind": e.Kind, "claim": e.Claim, "source": e.Source,
		"observed_at": e.ObservedAt, "digest": e.Digest, "provenance": prov,
	}
}
