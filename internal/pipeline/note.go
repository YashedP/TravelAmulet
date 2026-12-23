package pipeline

import (
	"html"
	"regexp"
	"strings"
	"unicode"
)

const (
	maxNote    = 200
	maxSection = 200
	// maxEntityRounds stops text such as "&amp;amp;lt;" from becoming markup after
	// the tags were removed.
	maxEntityRounds = 3
)

var (
	sectionMark = regexp.MustCompile(`^\s*/\*(.*?)\*/`)
	// A note that names an account or an address. Most are automatic: "Reverted
	// edits by …". It says something about a person, and nothing about the place.
	namesPerson = regexp.MustCompile(`(?i)(?:user(?:[ _]talk)?|special|benutzer|utilisateur)[ _]*:|\b\d{1,3}(?:\.\d{1,3}){3}\b|\b(?:[0-9a-f]{1,4}:){3,}|~2\d{3}-|@`)
	comments    = regexp.MustCompile(`(?s)/\*.*?\*/|<!--.*?-->`)
	templates   = regexp.MustCompile(`\{\{[^{}]*\}\}`)
	wikiLinks   = regexp.MustCompile(`\[\[(?:[^\[\]|]*\|)?([^\[\]|]*)\]\]`)
	webLinks    = regexp.MustCompile(`\[(?:https?:)?//[^\s\]]+\s*([^\]]*)\]`)
	webAddress  = regexp.MustCompile(`(?i)\b(?:[a-z][a-z0-9+.-]*://|www\.)\S+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|info|io|co|biz|ru|xyz|site|online|shop|top)\b\S*`)
	tags        = regexp.MustCompile(`<[^<>]*>`)
	quoteMarks  = regexp.MustCompile(`'{2,}`)
	leftMarkup  = regexp.MustCompile(`[\[\]{}<>|]`)
	afterLetter = regexp.MustCompile(`\s+([.,;:!?)])`)
)

// describeEdit splits an edit's summary into the section it names and a note
// that is safe to show. Either is empty when unknown or withheld.
//
// The summary is free text by a stranger. What comes out is plain text on one
// line with no markup, link, or address in it. The website must still never
// treat it as HTML, and no model may read it. What this cannot do is judge the
// words, so the note of an editor who is not signed in, who wrote most of what
// is later reverted, is withheld.
func describeEdit(comment string, anonymous bool) (section, note string) {
	if mark := sectionMark.FindStringSubmatch(comment); mark != nil {
		section = plainText(mark[1], maxSection)
		comment = comment[len(mark[0]):]
	}

	if namesPerson.MatchString(section) {
		section = ""
	}

	if anonymous || namesPerson.MatchString(html.UnescapeString(comment)) {
		return section, ""
	}

	return section, plainText(comment, maxNote)
}

func plainText(text string, limit int) string {
	for range maxEntityRounds {
		text = html.UnescapeString(text)
	}

	text = comments.ReplaceAllString(text, " ")
	text = templates.ReplaceAllString(text, " ")
	text = wikiLinks.ReplaceAllString(text, "$1")
	text = webLinks.ReplaceAllString(text, "$1")
	text = webAddress.ReplaceAllString(text, " ")
	text = tags.ReplaceAllString(text, " ")
	text = quoteMarks.ReplaceAllString(text, "")
	text = leftMarkup.ReplaceAllString(text, " ")

	// Control characters, and the invisible ones that turn text around.
	text = strings.Map(func(char rune) rune {
		switch {
		case unicode.IsSpace(char):
			return ' '
		case char == unicode.ReplacementChar, !unicode.IsPrint(char):
			return -1
		default:
			return char
		}
	}, text)

	text = afterLetter.ReplaceAllString(strings.Join(strings.Fields(text), " "), "$1")
	text = strings.Trim(text, " -–—:;,/")

	if letters := strings.IndexFunc(text, unicode.IsLetter); letters < 0 {
		return ""
	}

	runes := []rune(text)
	if len(runes) <= limit {
		return text
	}

	return strings.TrimSpace(string(runes[:limit-1])) + "…"
}
