package consumeriface_test

import (
	"testing"

	"golang.org/x/tools/go/analysis/analysistest"

	"github.com/YashedP/TravelAmulet/internal/tools/consumeriface"
)

func TestAnalyzer(t *testing.T) {
	t.Parallel()

	analysistest.Run(t, analysistest.TestData(), consumeriface.Analyzer, "consumerifacefixtures")
}
