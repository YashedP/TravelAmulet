package middleware

import (
	"net/http"
	"strings"

	"github.com/YashedP/TravelAmulet/internal/ctxkeys"
)

// WithURLPath adds the current URL's path to the context
func WithURLPath(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ctxWithPath := ctxkeys.Set(r.Context(), ctxkeys.URLPath, r.URL.Path)
		next.ServeHTTP(w, r.WithContext(ctxWithPath))
	})
}

// isWellKnownPath reports a request for a public, cacheable discovery document
// under /.well-known/. Those responses never set cookies and ignore request
// credentials, so a shared cache can serve them to anyone.
func isWellKnownPath(r *http.Request) bool {
	return strings.HasPrefix(r.URL.Path, wellKnownPathPrefix)
}

// isPublicDataPath reports a request for places, recent changes, or the example answer, which are the
// same for everybody and may be kept by a shared cache. Unlike the documents
// above they follow the ordinary CORS and credential rules.
func isPublicDataPath(r *http.Request) bool {
	return strings.HasPrefix(r.URL.Path, "/v1/places/") || r.URL.Path == "/v1/changes" || r.URL.Path == "/v1/answers/example"
}
