package service

import (
	"crypto/sha256"
	"errors"
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"

	"golang.org/x/text/cases"
	"golang.org/x/text/unicode/norm"
)

// MaxQuestionLength is in code points, after trimming.
const MaxQuestionLength = 400

// questionKeyVersion is part of every key. A change of the rules below needs a new one.
const questionKeyVersion = "1\x00"

var (
	ErrQuestionEmpty   = errors.New("question is empty")
	ErrQuestionTooLong = errors.New("question is too long")
	ErrQuestionInvalid = errors.New("question has characters that are not text")
)

// CleanQuestion trims a question, turns line breaks and tabs into spaces, and
// refuses what is not plain text: control characters, and the marks that make
// text read in another order than it is written.
func CleanQuestion(question string) (string, error) {
	question = strings.TrimSpace(strings.NewReplacer("\r\n", " ", "\n", " ", "\r", " ", "\t", " ").Replace(question))

	switch {
	case question == "":
		return "", ErrQuestionEmpty
	case !utf8.ValidString(question):
		return "", ErrQuestionInvalid
	case utf8.RuneCountInString(question) > MaxQuestionLength:
		return "", ErrQuestionTooLong
	case strings.ContainsFunc(question, func(char rune) bool {
		return unicode.IsControl(char) || unicode.Is(unicode.Bidi_Control, char) || char == utf8.RuneError
	}):
		return "", ErrQuestionInvalid
	case !strings.ContainsFunc(question, func(char rune) bool { return unicode.IsLetter(char) || unicode.IsNumber(char) }):
		return "", ErrQuestionEmpty
	}

	return question, nil
}

// questionKey is equal for questions that differ only in case, spacing, the
// form of their characters, and the punctuation at the end. A question holds
// all of its limits, such as a month or a budget, so equal keys have equal limits.
func questionKey(question string) []byte {
	normal := cases.Fold().String(norm.NFKC.String(question))
	normal = strings.TrimRight(strings.Join(strings.Fields(normal), " "), " .!?")
	key := sha256.Sum256([]byte(questionKeyVersion + normal))

	return key[:]
}

var (
	monthWords = regexp.MustCompile(`(?i)\b(january|jan|february|feb|march|april|apr|may|june|jun|july|jul|august|aug|september|sept|sep|october|oct|november|nov|december|dec)\b`)
	// "May" and "march" are also verbs, so they need one of these before them.
	monthLeads = regexp.MustCompile(`(?i)\b(in|during|early|mid|late|of|by|until|till|from|to|through|this|next|and|or|around|before|after|for|every|mid-)[\s-]*$`)
)

// monthIn finds the month in a question by its words. It is null unless the
// question names exactly one, because one month frames the whole answer.
func monthIn(question string) *int {
	names := []string{"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"}

	var found *int

	for _, at := range monthWords.FindAllStringIndex(question, -1) {
		word := strings.ToLower(question[at[0]:at[1]])
		if (word == "may" || word == "march") && !monthLeads.MatchString(question[:at[0]]) {
			continue
		}

		month := slices.Index(names, word[:3]) + 1
		if found != nil && *found != month {
			return nil
		}

		found = &month
	}

	return found
}
