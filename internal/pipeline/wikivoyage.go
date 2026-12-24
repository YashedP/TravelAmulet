package pipeline

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"time"
)

const (
	// WikivoyageAPI is English Wikivoyage's public API.
	WikivoyageAPI = "https://en.wikivoyage.org/w/api.php"

	// Wikimedia asks for one request after the other and names no rate. One a
	// second is 130 times what Wikivoyage's edits need.
	requestEvery   = time.Second
	requestTimeout = 20 * time.Second
	// maxLag makes Wikivoyage refuse us while its own databases are behind.
	maxLag = 5
	// maxReply is well above MediaWiki's own limit of 2 MB for a page.
	maxReply = 16 << 20
)

var (
	// errTryLater is a failure that has nothing to do with the page asked for.
	errTryLater = errors.New("wikivoyage is not answering")
	// errNoRevision means that a revision does not exist or is hidden.
	errNoRevision = errors.New("no such revision")
	errBadReply   = errors.New("unusable reply from Wikivoyage")
)

// tryLaterError carries how long the server asked us to wait.
type tryLaterError struct {
	after time.Duration
	err   error
}

func (e *tryLaterError) Error() string { return fmt.Sprintf("%s: %s", errTryLater, e.err) }
func (e *tryLaterError) Unwrap() []error {
	return []error{errTryLater, e.err}
}

// Article is a page as Wikivoyage has it.
type Article struct {
	PageID     int64     `db:"page_id"`
	Title      string    `db:"title"`
	Namespace  int32     `db:"namespace"`
	Model      string    `db:"model"`
	RevisionID int64     `db:"revision_id"`
	RevisedAt  time.Time `db:"revised_at"`
	Wikitext   string    `db:"wikitext"`
	Deleted    bool      `db:"deleted"`
}

// Wikivoyage reads pages, one request at a time and at most one a second.
type Wikivoyage struct {
	endpoint string
	client   *http.Client
	every    time.Duration
	last     time.Time
}

func NewWikivoyage(endpoint string) *Wikivoyage {
	return &Wikivoyage{endpoint: endpoint, client: &http.Client{Timeout: requestTimeout}, every: requestEvery}
}

// Revision returns a page as it was at one revision.
func (w *Wikivoyage) Revision(ctx context.Context, id int64) (*Article, error) {
	article, err := w.query(ctx, "revids", strconv.FormatInt(id, 10))
	if err == nil && article == nil {
		return nil, errNoRevision
	}

	return article, err
}

// ByTitle returns the newest state of the page with a title, or nil when there
// is none.
func (w *Wikivoyage) ByTitle(ctx context.Context, title string) (*Article, error) {
	return w.query(ctx, "titles", title)
}

// ByID returns the newest state of a page, or nil when it is gone.
func (w *Wikivoyage) ByID(ctx context.Context, id int64) (*Article, error) {
	return w.query(ctx, "pageids", strconv.FormatInt(id, 10))
}

type wikiReply struct {
	Error *struct {
		Code string `json:"code"`
		Info string `json:"info"`
	} `json:"error"`
	// Continue holds what to add to the request for the next part of a list.
	Continue map[string]string `json:"continue"`
	Query    struct {
		RecentChanges []listedEdit `json:"recentchanges"`
		LogEvents     []listedLog  `json:"logevents"`
		Pages         []struct {
			PageID    int64  `json:"pageid"`
			Namespace int32  `json:"ns"`
			Title     string `json:"title"`
			Missing   bool   `json:"missing"`
			Invalid   bool   `json:"invalid"`
			Revisions []struct {
				ID        int64     `json:"revid"`
				Timestamp time.Time `json:"timestamp"`
				Slots     struct {
					Main struct {
						Model   string  `json:"contentmodel"`
						Content *string `json:"content"`
					} `json:"main"`
				} `json:"slots"`
			} `json:"revisions"`
		} `json:"pages"`
	} `json:"query"`
}

func (w *Wikivoyage) query(ctx context.Context, by, value string) (*Article, error) {
	reply, err := w.get(ctx, url.Values{
		"action": {"query"}, "format": {"json"}, "formatversion": {"2"}, "maxlag": {strconv.Itoa(maxLag)},
		"prop": {"revisions"}, "rvprop": {"ids|timestamp|content"}, "rvslots": {"main"}, by: {value},
	})
	if err != nil {
		return nil, err
	}

	if len(reply.Query.Pages) == 0 {
		return nil, nil //nolint:nilnil // "No page" is an answer, as the callers say.
	}

	page := reply.Query.Pages[0]
	if page.Missing || page.Invalid {
		return nil, nil //nolint:nilnil // As above.
	}

	if len(page.Revisions) == 0 || page.PageID == 0 {
		return nil, fmt.Errorf("%w: page without a revision", errBadReply)
	}

	revision := page.Revisions[0]
	if revision.Slots.Main.Content == nil {
		// An administrator hid the text.
		return nil, errNoRevision
	}

	return &Article{
		PageID:     page.PageID,
		Title:      page.Title,
		Namespace:  page.Namespace,
		Model:      revision.Slots.Main.Model,
		RevisionID: revision.ID,
		RevisedAt:  revision.Timestamp,
		Wikitext:   *revision.Slots.Main.Content,
	}, nil
}

func (w *Wikivoyage) get(ctx context.Context, parameters url.Values) (*wikiReply, error) {
	if !sleep(ctx, time.Until(w.last.Add(w.every))) {
		return nil, fmt.Errorf("wait for a turn: %w", ctx.Err())
	}

	defer func() { w.last = time.Now() }()

	request, err := http.NewRequestWithContext(ctx, http.MethodGet, w.endpoint+"?"+parameters.Encode(), nil)
	if err != nil {
		return nil, fmt.Errorf("make request: %w", err)
	}

	// Go asks for a compressed reply by itself.
	request.Header.Set("User-Agent", UserAgent)

	response, err := w.client.Do(request)
	if err != nil {
		return nil, &tryLaterError{err: err}
	}

	defer func() { _ = response.Body.Close() }()

	if response.StatusCode != http.StatusOK {
		return nil, &tryLaterError{after: retryDelay(response, time.Minute), err: fmt.Errorf("%w: %s", errBadReply, response.Status)}
	}

	var reply wikiReply
	if err := json.NewDecoder(io.LimitReader(response.Body, maxReply)).Decode(&reply); err != nil {
		return nil, &tryLaterError{err: err}
	}

	if reply.Error != nil {
		problem := fmt.Errorf("%w: %s: %s", errBadReply, reply.Error.Code, reply.Error.Info)

		switch reply.Error.Code {
		case "maxlag", "ratelimited", "readonly":
			return nil, &tryLaterError{after: retryDelay(response, time.Minute), err: problem}
		default:
			return nil, problem
		}
	}

	return &reply, nil
}
