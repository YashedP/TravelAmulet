// Package aiservice is the client of the Python AI service in ai/.
package aiservice

import (
	"bytes"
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
	maxResponseBytes = 1 << 20
)

// ErrUnavailable reports that the AI service could not be reached in time or
// did not give a usable answer.
var ErrUnavailable = errors.New("ai service unavailable")

// ErrTimeout is an ErrUnavailable: the service answers, and its search took too long.
var ErrTimeout = fmt.Errorf("%w: search timed out", ErrUnavailable)

var (
	errUnexpectedStatus = errors.New("unexpected status")
	errIncompleteAnswer = errors.New("answer has no name or version")
)

// Client calls the AI service. Its transport sends traceparent, so the AI
// service continues the caller's trace.
type Client struct {
	baseURL    string
	httpClient *http.Client
	maxSilence time.Duration
}

// NewClient returns a client for the service at baseURL, an origin such as
// http://ai:8000.
func NewClient(baseURL string) *Client {
	return &Client{
		baseURL:    baseURL,
		httpClient: &http.Client{Transport: telemetry.HTTPTransport(nil)},
		maxSilence: maxSilence,
	}
}

// WithMaxSilence returns a client that gives up on an answer after another
// quiet time. Tests use it.
func (c *Client) WithMaxSilence(silence time.Duration) *Client {
	changed := *c
	changed.maxSilence = silence

	return &changed
}

// Hello asks the service for its name and version. Every failure wraps
// ErrUnavailable.
func (c *Client) Hello(ctx context.Context) (model.ServiceInfo, error) {
	var info model.ServiceInfo

	status, err := c.getJSON(ctx, helloPath, helloTimeout, &info)

	switch {
	case err != nil:
		return model.ServiceInfo{}, fmt.Errorf("%w: hello: %w", ErrUnavailable, err)
	case status != http.StatusOK:
		return model.ServiceInfo{}, fmt.Errorf("%w: hello: %w: %d", ErrUnavailable, errUnexpectedStatus, status)
	case info.Name == "" || info.Version == "":
		return model.ServiceInfo{}, fmt.Errorf("%w: hello: %w", ErrUnavailable, errIncompleteAnswer)
	}

	return info, nil
}

// getJSON decodes the reply of a GET into value when the status is 200, and
// returns the status.
func (c *Client) getJSON(ctx context.Context, path string, timeout time.Duration, value any) (int, error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	request, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+path, nil)
	if err != nil {
		return 0, fmt.Errorf("build request: %w", err)
	}

	response, err := c.httpClient.Do(request)
	if err != nil {
		return 0, fmt.Errorf("send request: %w", err)
	}

	defer func() { _ = response.Body.Close() }()

	// 202 is an answer too: why a climate is not there yet.
	if response.StatusCode != http.StatusOK && response.StatusCode != http.StatusAccepted {
		return response.StatusCode, nil
	}

	return response.StatusCode, decodeJSON(response.Body, value)
}

// post sends value as JSON. The caller closes the reply's body.
func (c *Client) post(ctx context.Context, path, accept string, value any) (*http.Response, error) {
	body, err := json.Marshal(value)
	if err != nil {
		return nil, fmt.Errorf("encode request: %w", err)
	}

	request, err := http.NewRequestWithContext(ctx, http.MethodPost, c.baseURL+path, bytes.NewReader(body))
	if err != nil {
		return nil, fmt.Errorf("build request: %w", err)
	}

	request.Header.Set("Content-Type", "application/json")
	request.Header.Set("Accept", accept)

	response, err := c.httpClient.Do(request)
	if err != nil {
		return nil, fmt.Errorf("send request: %w", err)
	}

	return response, nil
}

func decodeJSON(body io.Reader, value any) error {
	if err := json.NewDecoder(io.LimitReader(body, maxResponseBytes)).Decode(value); err != nil {
		return fmt.Errorf("decode answer: %w", err)
	}

	return nil
}
