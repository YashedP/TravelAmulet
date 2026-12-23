package model

// ServiceInfo names one running service and the version it was built from.
type ServiceInfo struct {
	Name    string `json:"name"`
	Version string `json:"version"`
}

// HelloResponse shows that a request reached the API and the AI service.
type HelloResponse struct {
	API ServiceInfo `json:"api"`
	AI  ServiceInfo `json:"ai"`
}
