//nolint:testpackage // The migrations are embedded in this package alone.
package db

import (
	"io/fs"
	"regexp"
	"strings"
	"testing"
)

// During a release the old and the new API run on the same schema for some
// minutes, and a release that is taken back leaves the old one on it for good. So
// a migration only adds, and what the code no longer uses goes in a later release.
// docs/releases.md, "Migrations".
func TestMigrationsKeepTheOldVersionRunning(t *testing.T) {
	t.Parallel()

	// Migrations up to this one are older than gradual releases.
	const lastBefore = "018"

	breaking := regexp.MustCompile(`(?i)\bDROP\s+(TABLE|COLUMN|VIEW|TYPE|FUNCTION)\b|\bRENAME\b|\bALTER\s+COLUMN\s+\S+\s+(SET\s+NOT\s+NULL|TYPE|SET\s+DATA\s+TYPE|DROP\s+DEFAULT)\b|\bTRUNCATE\b|\bADD\s+(COLUMN\s+)?(IF\s+NOT\s+EXISTS\s+)?\w+\s[^,;]*\bNOT\s+NULL\b[^,;]*`)
	reason := regexp.MustCompile(`(?m)^-- contract: \S.{20,}$`)

	files, err := fs.Glob(migrationsFS, "migrations/postgres/*.sql")
	if err != nil {
		t.Fatal(err)
	}

	for _, file := range files {
		name := file[strings.LastIndex(file, "/")+1:]
		if name[:3] <= lastBefore {
			continue
		}

		content, err := fs.ReadFile(migrationsFS, file)
		if err != nil {
			t.Fatal(err)
		}

		if problem := breaksTheOldVersion(string(content), breaking, reason); problem != "" {
			t.Errorf("%s: %q can break the version that still runs. Do it in a later release, and say why it is safe "+
				"in a line that begins with \"-- contract: \"", name, problem)
		}
	}

	for up, want := range map[string]bool{
		"CREATE TABLE a (b TEXT NOT NULL);":                                                        false,
		"ALTER TABLE a ADD COLUMN c TEXT;":                                                         false,
		"ALTER TABLE a ADD COLUMN c INTEGER NOT NULL DEFAULT 0;":                                   false,
		"ALTER TABLE a ADD COLUMN c INTEGER NOT NULL;":                                             true,
		"ALTER TABLE a DROP COLUMN c;":                                                             true,
		"ALTER TABLE a RENAME COLUMN c TO d;":                                                      true,
		"-- contract: nothing has read this column since release 41\nALTER TABLE a DROP COLUMN c;": false,
		"CREATE TABLE a (b TEXT);\n-- +goose Down\nDROP TABLE a;":                                  false,
		"-- This does not drop table a.\nCREATE INDEX i ON a (b);":                                 false,
		"ALTER TABLE a ALTER COLUMN c SET NOT NULL;":                                               true,
		"ALTER TABLE a ALTER COLUMN c TYPE BIGINT;":                                                true,
	} {
		if got := breaksTheOldVersion(up, breaking, reason) != ""; got != want {
			t.Errorf("%q: breaking = %v, want %v", up, got, want)
		}
	}
}

func breaksTheOldVersion(migration string, breaking, reason *regexp.Regexp) string {
	up, _, _ := strings.Cut(migration, "-- +goose Down")
	if reason.MatchString(up) {
		return ""
	}

	statements := regexp.MustCompile(`(?m)--.*$`).ReplaceAllString(up, "")

	for _, found := range breaking.FindAllString(statements, -1) {
		// A new column may be required when it has a default: the old version does
		// not name it.
		if strings.Contains(strings.ToUpper(found), "DEFAULT") && !strings.Contains(strings.ToUpper(found), "DROP DEFAULT") {
			continue
		}

		return strings.Join(strings.Fields(found), " ")
	}

	return ""
}
