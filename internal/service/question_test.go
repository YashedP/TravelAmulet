//nolint:testpackage // Tests the unexported key and month rules.
package service

import (
	"bytes"
	"testing"
)

func TestQuestionKey(t *testing.T) {
	t.Parallel()

	const question = "Warm in February, under $1,500?"

	for other, same := range map[string]bool{
		"warm  IN february,\u00a0under $1,500": true,
		"Warm in February, under $1,500 ?!":    true,
		"Ｗarm in February, under $1,500":       true,
		"Warm in March, under $1,500?":         false,
		"Warm in February, under $1,600?":      false,
		"Not warm in February, under $1,500?":  false,
	} {
		if got := bytes.Equal(questionKey(question), questionKey(other)); got != same {
			t.Errorf("same key for %q = %t, want %t", other, got, same)
		}
	}
}

func TestMonthIn(t *testing.T) {
	t.Parallel()

	for question, want := range map[string]int{
		"Somewhere warm in February with climbing": 2,
		"FEB or february, warm":                    2,
		"Skiing in late march":                     3,
		"Hiking next May":                          5,
		"mid-May hikes":                            5,
		"Sept beaches":                             9,
		"I may go somewhere warm":                  0,
		"May I bring a dog?":                       0,
		"A protest march to see":                   0,
		"June or July by the sea":                  0,
		"Where can I see the northern lights?":     0,
		"Marching bands and decent food":           0,
	} {
		got := 0
		if month := monthIn(question); month != nil {
			got = *month
		}

		if got != want {
			t.Errorf("month in %q = %d, want %d", question, got, want)
		}
	}
}
