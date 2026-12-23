package api

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net/http"
	"strings"
	"time"
)

// WriteCacheableJSON answers with JSON that is the same for every visitor and
// may be kept for maxAge. A client that has the same version gets a 304. The
// request must have come past CSRFProtection without a cookie being set.
func WriteCacheableJSON(ctx context.Context, w http.ResponseWriter, r *http.Request, maxAge time.Duration, value any) error {
	body, err := json.Marshal(value)
	if err != nil {
		return fmt.Errorf("encode cacheable json: %w", err)
	}

	sum := sha256.Sum256(body)
	tag := `"` + base64.RawURLEncoding.EncodeToString(sum[:12]) + `"`

	header := w.Header()
	header.Set("Cache-Control", fmt.Sprintf("public, max-age=%d", int(maxAge.Seconds())))
	header.Set("ETag", tag)
	// CORS adds it only for requests with an origin, and a cache needs it on all.
	if !strings.Contains(strings.Join(header.Values("Vary"), ","), "Origin") {
		header.Add("Vary", "Origin")
	}

	if strings.Contains(r.Header.Get("If-None-Match"), tag) {
		w.WriteHeader(http.StatusNotModified)

		return nil
	}

	WriteJSON(ctx, w, http.StatusOK, json.RawMessage(body))

	return nil
}
