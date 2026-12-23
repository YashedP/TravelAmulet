package pipeline //nolint:testpackage // Tests the choices themselves.

import (
	"strings"
	"testing"
	"unicode/utf8"
)

func TestDescribeEdit(t *testing.T) {
	t.Parallel()

	for _, tt := range []struct{ comment, section, note string }{
		{"/* Sleep */ Updated listing for Hotel Il Cardellino", "Sleep", "Updated listing for Hotel Il Cardellino"},
		{"/* */ ", "", ""},
		{"/* See */", "See", ""},
		{"copyedit per [[WV:Links to Wikipedia]] and [[WV:MoS|the ''style'' guide]]", "", "copyedit per WV:Links to Wikipedia and the style guide"},
		{"Landline has discontinued service: https://landline.com/duluth", "", "Landline has discontinued service"},
		{"best hotel at cheap-rooms.example.com/x now, see [https://spam.example our site]", "", "best hotel at now, see our site"},
		{"<script>alert(1)</script> hours", "", "alert(1) hours"},
		{"&amp;lt;img src=x onerror=alert(1)&amp;gt; hours", "", "hours"},
		{"a < b <b", "", "a b b"},
		{"right\u202eto\u200bleft\x00\u0007", "", "righttoleft"},
		{"two\nlines\tand  spaces", "", "two lines and spaces"},
		{"Reverted edits by [[Special:Contributions/192.0.2.7|192.0.2.7]] ([[User talk:192.0.2.7|talk]])", "", ""},
		{"Undid revision by ~2026-12345-6", "", ""},
		{"write to me@example.com", "", ""},
		{"/* User:Someone */ hello", "", "hello"},
		{"...!!!", "", ""},
		{"日本語の要約", "", "日本語の要約"}, //nolint:gosmopolitan // Other scripts are kept.
	} {
		if section, note := describeEdit(tt.comment, false); section != tt.section || note != tt.note {
			t.Errorf("describeEdit(%q) = %q, %q, want %q, %q", tt.comment, section, note, tt.section, tt.note)
		}
	}

	if section, note := describeEdit("/* Eat */ anything", true); section != "Eat" || note != "" {
		t.Errorf("a stranger's edit = %q, %q, want the section only", section, note)
	}

	if _, note := describeEdit(strings.Repeat("é", 500), false); utf8.RuneCountInString(note) != maxNote || !strings.HasSuffix(note, "…") {
		t.Errorf("long note has %d characters: %q", utf8.RuneCountInString(note), note)
	}
}
