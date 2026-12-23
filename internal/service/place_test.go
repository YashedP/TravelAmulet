//nolint:testpackage // Tests the unexported choice of passages.
package service

import (
	"strconv"
	"strings"
	"testing"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
)

// Hypothesis: a long article shows only its first sections, or leaves out what
// the answer cited.
func TestChoosePassages(t *testing.T) {
	t.Parallel()

	sections := []string{"", "Districts", "Understand > History", "Get in", "Get in > By plane", "See", "Do", "Eat", "Eat > Budget", "Sleep", "Stay safe", "Go next"}
	passages := make([]repository.PassageRow, 0, 3*len(sections))

	for _, section := range sections {
		for range 3 {
			passages = append(passages, repository.PassageRow{ID: strconv.Itoa(len(passages)), SectionPath: section})
		}
	}

	chosen := choosePassages(passages, []model.Cite{{PassageID: "35"}, {PassageID: "gone"}})
	ids := make([]string, 0, len(chosen))

	for _, passage := range chosen {
		ids = append(ids, passage.ID)
	}

	// First one of each useful section, then more about its history and what to see.
	if got := strings.Join(ids, " "); got != "0 6 7 8 9 15 16 18 21 27 30 35" {
		t.Errorf("chosen = %s", got)
	}

	if short := choosePassages(passages[33:], nil); len(short) != 3 {
		t.Errorf("a short article shows %d of 3 passages", len(short))
	}
}

func TestSectionAnchor(t *testing.T) {
	t.Parallel()

	for path, want := range map[string]string{
		"":                       "",
		"Stay safe":              "#Stay_safe",
		"See > Museums & cafés":  "#Museums_&_caf%C3%A9s",
		"Sleep > Budget":         "#Sleep",
		"Do > 100% \"fun\" <b>x": "#100%25_%22fun%22_%3Cb%3Ex",
	} {
		if got := sectionAnchor(path); got != want {
			t.Errorf("anchor of %q = %q, want %q", path, got, want)
		}
	}
}

func TestRegionOf(t *testing.T) {
	t.Parallel()

	for _, test := range []struct{ kind, parent, parentKind, want string }{
		{"city", "Krabi Province", "region", "Krabi Province"},
		{"district", "Kyoto", "city", "Kyoto"},
		{"region", "Canary Islands", "region", "Canary Islands"},
		{"city", "Springfield (region)", "region", "Springfield"},
		{"city", "Singapore", "country", ""},
		{"country", "Nordic countries", "region", ""},
		{"country", "Europe", "continent", ""},
	} {
		got := ""
		if region := regionOf(&repository.PlaceRow{Kind: test.kind, ParentTitle: &test.parent, ParentKind: &test.parentKind}); region != nil {
			got = *region
		}

		if got != test.want {
			t.Errorf("region of a %s in %s = %q, want %q", test.kind, test.parent, got, test.want)
		}
	}
}
