// Copy to cmd/cache-probe/main.go in the pinned AutoCache checkout and build.
// Offline bridge: unchanged upstream injector, no API key or network call.
package main

import (
 "encoding/json"
 "os"
 "autocache/internal/cache"
 "autocache/internal/config"
 "autocache/internal/types"
 "github.com/sirupsen/logrus"
)

func main() {
 var req types.AnthropicRequest
 if err := json.NewDecoder(os.Stdin).Decode(&req); err != nil { panic(err) }
 logger := logrus.New()
 logger.SetLevel(logrus.ErrorLevel)
 cfg := &config.Config{TokenizerMode:"offline"}
 injector := cache.NewCacheInjectorWithConfig(types.StrategyModerate, cfg, logger)
 meta, err := injector.InjectCacheControl(&req)
 if err != nil { panic(err) }
 if err := json.NewEncoder(os.Stdout).Encode(map[string]interface{}{"payload": &req, "estimates": meta}); err != nil { panic(err) }
}
