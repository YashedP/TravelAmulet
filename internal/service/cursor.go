package service

import (
	"encoding/base64"
	"errors"
	"strings"
	"time"

	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

var ErrInvalidCursor = errors.New("invalid cursor")

// encodeTimeCursor names the last row of a page that is ordered by time and id.
func encodeTimeCursor(at timestamp.Time, id string) string {
	return base64.RawURLEncoding.EncodeToString([]byte(at.String() + " " + id))
}

func decodeTimeCursor(cursor string) (timestamp.Time, string, error) {
	raw, err := base64.RawURLEncoding.DecodeString(cursor)
	if err != nil {
		return timestamp.Time{}, "", ErrInvalidCursor
	}

	at, id, found := strings.Cut(string(raw), " ")
	if !found || id == "" || strings.ContainsRune(id, 0) {
		return timestamp.Time{}, "", ErrInvalidCursor
	}

	parsed, err := time.Parse(time.RFC3339, at)
	if err != nil {
		return timestamp.Time{}, "", ErrInvalidCursor
	}

	return timestamp.From(parsed), id, nil
}
