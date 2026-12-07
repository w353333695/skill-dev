package cobracli

import (
	"strings"
	"testing"

	"api-cli/internal/spec"
)

// TestGlobalTLSFlags 验证 mTLS 三个全局 flag：注册到位、默认空、--help 文案可用、
// globalOpts 把值原样映射进 engine.Options（成对校验在 engine，这里只管透传路径）。
func TestGlobalTLSFlags(t *testing.T) {
	raw := []byte(`
spec: api-cli/v1
service: { name: s, default_endpoint: backend, endpoints: { backend: { base_url: http://x, auth: none } } }
resources:
  r:
    operations:
      read: { method: GET, path: "/r/{id}", params: { id: { in: path, type: string, required: true } } }
`)
	tr, err := spec.Parse(raw)
	if err != nil {
		t.Fatal(err)
	}
	root, _ := Build(tr)

	// 1) 注册 + 默认空（存量清单/调用零变化）
	pf := root.PersistentFlags()
	for _, name := range []string{"cert", "key", "cacert"} {
		f := pf.Lookup(name)
		if f == nil {
			t.Fatalf("--%s 未注册", name)
		}
		if f.DefValue != "" {
			t.Errorf("--%s 默认值应为空，got %q", name, f.DefValue)
		}
		if !strings.Contains(f.Usage, "默认") {
			t.Errorf("--%s 的 help 应注明默认值，got %q", name, f.Usage)
		}
	}

	// 2) globalOpts 映射
	cmd, _, _ := root.Find([]string{"r", "read"})
	_ = cmd.ParseFlags(nil) // 触发 persistent flag 合并进 cmd.Flags()（cobra 真实 Execute 路径会自动做）
	for name, val := range map[string]string{"cert": "/p/c.pem", "key": "/p/k.pem", "cacert": "/p/ca.pem"} {
		if err := cmd.Flags().Set(name, val); err != nil {
			t.Fatal(err)
		}
	}
	opts, err := globalOpts(cmd)
	if err != nil {
		t.Fatal(err)
	}
	if opts.ClientCert != "/p/c.pem" || opts.ClientKey != "/p/k.pem" || opts.CACert != "/p/ca.pem" {
		t.Fatalf("mTLS flag 未映射到 Options：cert=%q key=%q ca=%q", opts.ClientCert, opts.ClientKey, opts.CACert)
	}

	// 3) 不给 flag 时三项皆空
	root2, _ := Build(tr)
	cmd2, _, _ := root2.Find([]string{"r", "read"})
	_ = cmd2.ParseFlags(nil)
	opts2, err := globalOpts(cmd2)
	if err != nil {
		t.Fatal(err)
	}
	if opts2.ClientCert != "" || opts2.ClientKey != "" || opts2.CACert != "" {
		t.Fatalf("未给 mTLS flag 时应为空：cert=%q key=%q ca=%q", opts2.ClientCert, opts2.ClientKey, opts2.CACert)
	}
}
