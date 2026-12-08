package cobracli

import (
	"bytes"
	"io"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"

	"api-cli/internal/spec"
)

// TestPositionalPathParamsNeverSwap 端到端：两个路径参数的操作，位置参数永远不会填错位置。
//
// 每一轮都重新 Parse（map 遍历顺序不同）→ Build 命令树 → 真执行，记录服务端收到的请求路径。
// 修复前（params 顺序不确定）40 轮里几乎必然出现 /kv/k1/key/password 这样的对调请求。
func TestPositionalPathParamsNeverSwap(t *testing.T) {
	var mu sync.Mutex
	var paths []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		paths = append(paths, r.URL.Path)
		mu.Unlock()
		w.Write([]byte(`{"code":0,"data":{"value":"eA=="}}`))
	}))
	defer srv.Close()
	raw := bytes.ReplaceAll([]byte(`
spec: api-cli/v1
service: { name: s, default_endpoint: b, endpoints: { b: { base_url: REPLACEME, auth: none } } }
resources:
  kv:
    operations:
      get_value:
        method: GET
        path: /kv/{name}/key/{key}
        params:
          key: { in: path, required: true }
          name: { in: path, required: true }
`), []byte("REPLACEME"), []byte(srv.URL))

	const rounds = 40
	for i := 0; i < rounds; i++ {
		tr, err := spec.Parse(raw)
		if err != nil {
			t.Fatal(err)
		}
		root, err := Build(tr)
		if err != nil {
			t.Fatal(err)
		}
		root.SetOut(io.Discard)
		root.SetErr(io.Discard)
		root.SetArgs([]string{"kv", "get_value", "password", "k1", "--format", "json"})
		if err := root.Execute(); err != nil {
			t.Fatalf("第 %d 轮执行失败: %v", i, err)
		}
	}
	mu.Lock()
	defer mu.Unlock()
	if len(paths) != rounds {
		t.Fatalf("应收到 %d 个请求，实际 %d 个", rounds, len(paths))
	}
	for i, p := range paths {
		if p != "/kv/password/key/k1" {
			t.Fatalf("第 %d 个请求的路径是 %s，期望 /kv/password/key/k1（位置参数填错了）", i, p)
		}
	}
}
