package service

import (
	"context"
	"fmt"

	"github.com/YashedP/TravelAmulet/internal/model"
)

type helloAIClient interface {
	Hello(ctx context.Context) (model.ServiceInfo, error)
}

// HelloService proves the path from the API to the AI service.
type HelloService struct {
	api model.ServiceInfo
	ai  helloAIClient
}

func NewHelloService(name, version string, ai helloAIClient) *HelloService {
	return &HelloService{
		api: model.ServiceInfo{Name: name, Version: version},
		ai:  ai,
	}
}

func (s *HelloService) Hello(ctx context.Context) (model.HelloResponse, error) {
	ai, err := s.ai.Hello(ctx)
	if err != nil {
		return model.HelloResponse{}, fmt.Errorf("ask ai service: %w", err)
	}

	return model.HelloResponse{API: s.api, AI: ai}, nil
}
