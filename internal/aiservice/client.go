// Package aiservice is the client of the Python AI service in ai/.
package aiservice

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"time"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
)

const (
	helloPath    = "/v1/hello"
	helloTimeout = 2 * time.Second
	// maxResponseBytes bounds how much of an answer is read.
	maxResponseBytes = 64 << 10
)

// ErrUnavailable reports that the AI service could not be reached in time or
// did not give a usable answer.
var ErrUnavailable = errors.New("ai service unavailable")

var (
	errUnexpectedStatus = errors.New("unexpected status")
	errIncompleteAnswer = errors.New("answer has no name or version")
)

// Client calls the AI service. Its transport sends traceparent, so the AI
// service continues the caller's trace.
type Client struct {
	baseURL    string
	httpClient *http.Client
}

// NewClient returns a client for the service at baseURL, an origin such as
// http://ai:8000.
func NewClient(baseURL string) *Client {
	return &Client{
		baseURL:    baseURL,
		httpClient: &http.Client{Transport: telemetry.HTTPTransport(nil)},
	}
}

// Hello asks the service for its name and version. Every failure wraps
// ErrUnavailable.
func (c *Client) Hello(ctx context.Context) (model.ServiceInfo, error) {
	ctx, cancel := context.WithTimeout(ctx, helloTimeout)
	defer cancel()

	info, err := c.hello(ctx)
	if err != nil {
		return model.ServiceInfo{}, fmt.Errorf("%w: hello: %w", ErrUnavailable, err)
	}

	return info, nil
}

func (c *Client) hello(ctx context.Context) (model.ServiceInfo, error) {
	var info model.ServiceInfo

	request, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+helloPath, nil)
	if err != nil {
		return info, fmt.Errorf("build request: %w", err)
	}

	response, err := c.httpClient.Do(request)
	if err != nil {
		return info, fmt.Errorf("send request: %w", err)
	}

	defer func() { _ = response.Body.Close() }()

	if response.StatusCode != http.StatusOK {
		return info, fmt.Errorf("%w: %d", errUnexpectedStatus, response.StatusCode)
	}

	if err := json.NewDecoder(io.LimitReader(response.Body, maxResponseBytes)).Decode(&info); err != nil {
		return info, fmt.Errorf("decode answer: %w", err)
	}

	if info.Name == "" || info.Version == "" {
		return info, errIncompleteAnswer
	}

	return info, nil
}
