package service

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"sync"

	"github.com/YashedP/TravelAmulet/internal/aiservice"
	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
)

const (
	pagePassages    = 12
	placesInside    = 6
	introduction    = "Introduction"
	sectionDivider  = " > "
	advisorySection = "Advisory"
	changeURL       = "https://en.wikivoyage.org/w/index.php?diff="
	logURL          = "https://en.wikivoyage.org/w/index.php?title=Special:Log&logid="
)

type placeAIClient interface {
	Climate(ctx context.Context, placeID string) (aiservice.PlaceClimate, error)
	Advisory(ctx context.Context, placeID string) (*model.Advisory, model.AdvisoryStatus, error)
}

var _ placeAIClient = (*aiservice.Client)(nil)

// PlaceService turns the loader's articles into the places the website shows.
type PlaceService struct {
	places repository.PlaceRepository
	ai     placeAIClient
}

func NewPlaceService(places repository.PlaceRepository, ai placeAIClient) *PlaceService {
	return &PlaceService{places: places, ai: ai}
}

// PlacePage is a place's page, and whether it may be kept for others.
type PlacePage struct {
	model.PlacePage

	// Complete is false when the climate or the advisory could not be read now.
	Complete bool
}

// Page returns what the page of a place shows. answer is nil, or the answer the
// visitor came from: its cites are marked. Without a page the error is
// repository.ErrPlaceNotFound.
func (s *PlaceService) Page(ctx context.Context, slug string, answer *model.Answer) (*PlacePage, error) {
	row, err := s.places.BySlug(ctx, slug)
	if err != nil {
		return nil, fmt.Errorf("find place: %w", err)
	}

	if !hasPage(row.Kind) {
		return nil, repository.ErrPlaceNotFound
	}

	ancestors, err := s.places.Ancestors(ctx, row.ID)
	if err != nil {
		return nil, fmt.Errorf("find way to place: %w", err)
	}

	passages, err := s.places.Passages(ctx, row.ID)
	if err != nil {
		return nil, fmt.Errorf("find passages: %w", err)
	}

	inside, err := s.places.Inside(ctx, row.ID, kindsWithPage(), placesInside)
	if err != nil {
		return nil, fmt.Errorf("find places inside place: %w", err)
	}

	page := &PlacePage{}
	page.Inside = make([]model.PlaceLink, 0, len(inside))

	for _, place := range inside {
		page.Inside = append(page.Inside, model.PlaceLink{ID: place.Slug, Name: placeName(place.Title)})
	}

	page.Breadcrumb = breadcrumb(ancestors)
	page.Passages = []model.Passage{}
	page.Cites = []model.Cite{}
	page.Place, page.Complete = s.withFacts(ctx, row)

	var cites []model.Cite

	if answer != nil {
		page.Question = &answer.Question
		cites = allCites(answer)
	}

	for _, passage := range choosePassages(passages, cites) {
		page.Passages = append(page.Passages, articlePassage(row, passage.ID, passage.SectionPath, passage.Text))

		for _, cite := range cites {
			// A passage's id is made from its text, so the offsets still fit.
			if cite.PassageID == passage.ID {
				page.Cites = append(page.Cites, cite)
			}
		}
	}

	return page, nil
}

// featuredPlaces are the places on the home page: towns over a wide spread of
// climates, by Wikivoyage's page id. The climate command stored each of them.
func featuredPlaces() []string {
	return []string{
		"wv-15506", // Ilulissat
		"wv-29548", // Reykjavík
		"wv-20053", // London
		"wv-19798", // Lisbon
		"wv-21485", // Marrakech
		"wv-10092", // Dubai
		"wv-23734", // Nairobi
		"wv-5909",  // Cape Town
		"wv-17083", // Kathmandu
		"wv-2613",  // Bangkok
		"wv-36215", // Tokyo
		"wv-34839", // Sydney
		"wv-4989",  // Buenos Aires
		"wv-22140", // Mexico City
	}
}

// Featured returns the places on the home page. One without a stored climate is left out.
func (s *PlaceService) Featured(ctx context.Context) ([]model.FeaturedPlace, error) {
	ids := featuredPlaces()

	climates, err := s.places.StoredClimates(ctx, ids)
	if err != nil {
		return nil, fmt.Errorf("find featured places: %w", err)
	}

	featured := make([]model.FeaturedPlace, 0, len(ids))

	for _, id := range ids {
		row, ok := climates[id]
		if !ok {
			continue
		}

		featured = append(featured, model.FeaturedPlace{
			ID:   row.Slug,
			Name: placeName(row.Title),
			Climate: model.Climate{
				Months:    row.Months,
				FirstYear: row.FirstYear,
				LastYear:  row.LastYear,
				Source:    "Open-Meteo.com",
				SourceURL: "https://open-meteo.com/",
			},
		})
	}

	return featured, nil
}

// Changes returns the edits that search already knows, newest first. The section,
// the note, and the size are null when the feed did not say or we withheld them.
func (s *PlaceService) Changes(ctx context.Context, cursor string, limit int) (*model.ChangeListResponse, error) {
	var before *repository.ChangeBoundary

	if cursor != "" {
		at, id, err := decodeTimeCursor(cursor)
		if err != nil {
			return nil, err
		}

		change, err := strconv.ParseInt(id, 10, 64)
		if err != nil {
			return nil, ErrInvalidCursor
		}

		before = &repository.ChangeBoundary{EditedAt: at, ID: change}
	}

	rows, err := s.places.Changes(ctx, before, limit+1)
	if err != nil {
		return nil, fmt.Errorf("find changes: %w", err)
	}

	since, err := s.places.ChangesCompleteSince(ctx)
	if err != nil {
		return nil, fmt.Errorf("find start of changes: %w", err)
	}

	page := &model.ChangeListResponse{Items: []model.Change{}, CompleteSince: since}

	if len(rows) > limit {
		rows = rows[:limit]
		last := rows[limit-1]
		next := encodeTimeCursor(last.EditedAt, strconv.FormatInt(last.ID, 10))
		page.NextCursor = &next
	}

	for _, row := range rows {
		change := model.Change{
			ID:       strings.ReplaceAll(row.Key, ":", "-"),
			Article:  row.Title,
			Section:  row.Section,
			Note:     row.Note,
			Bytes:    row.BytesChanged,
			EditedAt: row.EditedAt,
			URL:      changePage(row.Key),

			SearchableAt: row.SearchableAt,
			Bot:          row.Bot,
		}

		if hasPage(row.Kind) {
			change.PlaceID = &row.Slug
		}

		page.Items = append(page.Items, change)
	}

	return page, nil
}

// changePage is where Wikivoyage shows a change: what an edit did, or the log
// entry of a move or a restore.
func changePage(key string) string {
	if id, logged := strings.CutPrefix(key, "log:"); logged {
		return logURL + id
	}

	return changeURL + strings.TrimPrefix(key, "rev:")
}

var errNoSuchPlaces = errors.New("answer names no place we have")

// Hydrate turns the places of an answer into what the website shows. Places
// without a page are left out. It reports false when a climate or an advisory
// could not be read now.
func (s *PlaceService) Hydrate(ctx context.Context, found *aiservice.AnswerPlaces) (*HydratedPlaces, error) {
	ids := make([]string, 0, len(found.Places)+len(found.Passages))
	for _, place := range found.Places {
		ids = append(ids, place.PlaceID)
	}

	for _, passage := range found.Passages {
		ids = append(ids, passage.PlaceID)
	}

	slices.Sort(ids)

	rows, err := s.places.ByIDs(ctx, slices.Compact(ids))
	if err != nil {
		return nil, fmt.Errorf("find places: %w", err)
	}

	result := &HydratedPlaces{
		Slugs:    map[string]string{},
		Complete: true,
	}
	result.Passages = hydratePassages(found.Passages, rows)

	var (
		ranked []*repository.PlaceRow
		reads  sync.WaitGroup
	)

	for _, place := range found.Places {
		row, ok := rows[place.PlaceID]
		if !ok || !hasPage(row.Kind) || result.Slugs[row.ID] != "" {
			continue
		}

		result.Slugs[row.ID] = row.Slug
		ranked = append(ranked, row)
		result.Places = append(result.Places, model.RankedPlace{
			Rank:    len(ranked),
			Matches: hydrateMatches(place.Matches, result.Passages),
		})
	}

	if len(ranked) == 0 {
		return nil, errNoSuchPlaces
	}

	complete := make([]bool, len(ranked))
	for index, row := range ranked {
		reads.Go(func() {
			result.Places[index].Place, complete[index] = s.withFacts(ctx, row)
		})
	}

	reads.Wait()

	result.Complete = !slices.Contains(complete, false)

	return result, nil
}

// withFacts adds the climate and the advisory, read at the same time. It
// reports false when one of them could not be read now.
func (s *PlaceService) withFacts(ctx context.Context, row *repository.PlaceRow) (model.Place, bool) {
	place := model.Place{
		ID:         row.Slug,
		Name:       placeName(row.Title),
		Kind:       placeKind(row.Kind),
		Region:     regionOf(row),
		ArticleURL: row.URL,
		RevisedAt:  row.RevisedAt,
	}

	if row.Country != nil {
		country := placeName(*row.Country)
		place.Country = &country
	}

	var reads sync.WaitGroup

	reads.Go(func() {
		found, err := s.ai.Climate(ctx, row.ID)
		place.Climate, place.ClimateStatus = found.Climate, found.Status
		place.ClimateReason, place.ClimateRetryAt = found.Reason, found.RetryAt

		if err != nil {
			slog.WarnContext(ctx, "climate not read", "error", err)
		}
	})
	reads.Go(func() {
		var err error

		place.Advisory, place.AdvisoryStatus, err = s.ai.Advisory(ctx, row.ID)
		if err != nil {
			slog.WarnContext(ctx, "advisory not read", "error", err)
		}
	})
	reads.Wait()

	complete := place.ClimateStatus != model.ClimateUnavailable && place.AdvisoryStatus != model.AdvisoryUnavailable

	return place, complete
}

// HydratedPlaces are the places of an answer. Slugs maps the database's ids to
// page addresses.
type HydratedPlaces struct {
	model.AnswerPlaces

	Slugs    map[string]string
	Complete bool
}

func hydratePassages(found []aiservice.FoundPassage, rows map[string]*repository.PlaceRow) map[string]model.Passage {
	passages := make(map[string]model.Passage, len(found))

	for _, passage := range found {
		if passage.Source == model.PassageSourceAdvisory {
			if !strings.HasPrefix(passage.URL, "https://travel.state.gov/") {
				continue
			}

			passages[passage.ID] = model.Passage{
				ID:        passage.ID,
				Source:    model.PassageSourceAdvisory,
				Article:   "US travel advisory: " + placeName(passage.Country),
				Section:   advisorySection,
				URL:       passage.URL,
				RevisedAt: passage.IssuedAt,
				Text:      passage.Text,
			}

			continue
		}

		if row, ok := rows[passage.PlaceID]; ok {
			passages[passage.ID] = articlePassage(row, passage.ID, passage.SectionPath, passage.Text)
		}
	}

	return passages
}

// hydrateMatches drops a match without its passage, and offsets that are wrong.
func hydrateMatches(found []model.Match, passages map[string]model.Passage) []model.Match {
	matches := make([]model.Match, 0, len(found))

	for _, match := range found {
		passage, ok := passages[match.PassageID]
		if !ok {
			continue
		}

		if match.Start == nil || match.End == nil || match.Quote == nil ||
			!citeFits(model.Cite{Start: *match.Start, End: *match.End, Quote: *match.Quote}, passage.Text) {
			match = model.Match{PassageID: match.PassageID}
		}

		matches = append(matches, match)
	}

	return matches
}

// citeFits reports whether the offsets, counted in code points, give the quote.
func citeFits(cite model.Cite, text string) bool {
	points := []rune(text)

	return cite.Start >= 0 && cite.Start < cite.End && cite.End <= len(points) &&
		string(points[cite.Start:cite.End]) == cite.Quote
}

func articlePassage(row *repository.PlaceRow, id, sectionPath, text string) model.Passage {
	section := sectionPath
	if section == "" {
		section = introduction
	}

	return model.Passage{
		ID:         id,
		Source:     model.PassageSourceWikivoyage,
		Article:    row.Title,
		Section:    section,
		URL:        row.URL + sectionAnchor(sectionPath),
		RevisionID: &row.RevisionID,
		RevisedAt:  row.RevisedAt,
		Text:       text,
	}
}

// sectionAnchor links to a section. "Eat" and "Sleep" both have the price
// ranges below them, and only the first of two equal headings has its plain
// name as its address, so those link to the section above.
func sectionAnchor(sectionPath string) string {
	if sectionPath == "" {
		return ""
	}

	steps := strings.Split(sectionPath, sectionDivider)
	heading := steps[len(steps)-1]

	if slices.Contains([]string{"Budget", "Mid-range", "Splurge"}, heading) {
		heading = steps[0]
	}

	return "#" + (&url.URL{Fragment: strings.ReplaceAll(heading, " ", "_")}).EscapedFragment()
}

func kindsWithPage() []string {
	return []string{"city", "district", "park", "region", "country"}
}

func hasPage(kind string) bool {
	return placeKind(kind) != ""
}

func placeKind(kind string) model.PlaceKind {
	switch kind {
	case "city", "district", "park":
		return model.PlaceKindTown
	case "region":
		return model.PlaceKindRegion
	case "country":
		return model.PlaceKindCountry
	default:
		return ""
	}
}

// placeName drops what Wikivoyage adds to tell two articles apart, as in
// "Georgia (country)".
func placeName(title string) string {
	if name, _, found := strings.Cut(title, " ("); found && strings.HasSuffix(title, ")") {
		return name
	}

	return title
}

// regionOf is the article one step up when that is a region, or the town of a
// district. A country has none, although Wikivoyage puts it in one.
func regionOf(row *repository.PlaceRow) *string {
	if row.ParentTitle == nil || row.ParentKind == nil || placeKind(row.Kind) == model.PlaceKindCountry {
		return nil
	}

	switch placeKind(*row.ParentKind) {
	case model.PlaceKindRegion, model.PlaceKindTown:
		region := placeName(*row.ParentTitle)

		return &region
	case model.PlaceKindCountry:
		return nil
	default:
		return nil
	}
}

func breadcrumb(ancestors []repository.PlaceName) []model.Crumb {
	crumbs := make([]model.Crumb, 0, len(ancestors))

	for _, step := range ancestors {
		crumb := model.Crumb{Name: placeName(step.Title)}
		if hasPage(step.Kind) {
			crumb.ID = &step.Slug
		}

		crumbs = append(crumbs, crumb)
	}

	return crumbs
}

func allCites(answer *model.Answer) []model.Cite {
	var cites []model.Cite

	add := func(cite model.Cite) {
		if !slices.Contains(cites, cite) {
			cites = append(cites, cite)
		}
	}

	for _, segment := range answer.Lead {
		if segment.Cite != nil {
			add(*segment.Cite)
		}
	}

	for _, claim := range answer.Claims {
		add(claim.Cite)
	}

	return cites
}

// choosePassages picks up to 12 passages and returns them in the article's
// order: the introduction, what the answer cites, the first passage of each
// section that helps to choose a place, and then what else those sections say.
func choosePassages(passages []repository.PassageRow, cites []model.Cite) []repository.PassageRow {
	chosen := map[int]bool{}

	choose := func(wanted func(index int, passage repository.PassageRow) bool) {
		for index, passage := range passages {
			if len(chosen) < pagePassages && !chosen[index] && wanted(index, passage) {
				chosen[index] = true
			}
		}
	}

	choose(func(index int, passage repository.PassageRow) bool { return index == 0 && passage.SectionPath == "" })
	choose(func(_ int, passage repository.PassageRow) bool {
		return slices.ContainsFunc(cites, func(cite model.Cite) bool { return cite.PassageID == passage.ID })
	})

	sections := []string{"Understand", "See", "Do", "Eat", "Sleep", "Stay safe", "Get in", "Get around", "Drink", "Buy"}
	for _, section := range sections {
		found := false

		choose(func(_ int, passage repository.PassageRow) bool {
			first := !found && topSection(passage.SectionPath) == section
			found = found || first

			return first
		})
	}

	for _, section := range sections {
		choose(func(_ int, passage repository.PassageRow) bool { return topSection(passage.SectionPath) == section })
	}

	choose(func(int, repository.PassageRow) bool { return len(passages) <= pagePassages })

	result := make([]repository.PassageRow, 0, len(chosen))

	for index, passage := range passages {
		if chosen[index] {
			result = append(result, passage)
		}
	}

	return result
}

func topSection(sectionPath string) string {
	top, _, _ := strings.Cut(sectionPath, sectionDivider)

	return top
}
