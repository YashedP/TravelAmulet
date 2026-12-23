package service

import (
	"context"
	"errors"
	"log/slog"
	"sync"
	"time"

	"github.com/YashedP/TravelAmulet/internal/aiservice"
)

// versionAge is how long a known version is used before the AI service is asked again.
const versionAge = 30 * time.Second

// currentVersion remembers which prompt and model write answers now. While the
// AI service is down, the last version it named still counts, so cached answers
// stay available then.
type currentVersion struct {
	ai answerAIClient

	mu       sync.Mutex
	versions aiservice.AnswerVersions
	asked    time.Time
}

// get returns the version, and false when no model writes or it is not known.
func (v *currentVersion) get(ctx context.Context) (aiservice.AnswerVersions, bool) {
	v.mu.Lock()
	defer v.mu.Unlock()

	if time.Since(v.asked) > versionAge {
		versions, err := v.ai.AnswerVersion(ctx)

		switch {
		case err == nil:
			v.versions = versions
		case errors.Is(err, aiservice.ErrNoAnswers):
			v.versions = aiservice.AnswerVersions{}
		default:
			slog.WarnContext(ctx, "answer version not read", "error", err)
		}

		// A visitor who left says nothing about the service.
		if ctx.Err() == nil {
			v.asked = time.Now()
		}
	}

	return v.versions, v.versions.Prompt != nil && v.versions.Model != nil
}
