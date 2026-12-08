package spec

import (
	"reflect"
	"testing"

	"api-cli/internal/tree"
)

// TestParseParamsOrderDeterministic 路径参数的顺序必须确定：等于路径模板里占位符出现的顺序。
//
// 背景（2026-12-08 实测踩坑）：清单 params 是 map，遍历顺序每个进程启动都不同；位置参数按参数顺序
// 依次取值，于是 `kv get_value <name> <key>` 约六分之一的调用发成 `/kv/<key>/key/<name>`。
// 这个用例在同一个进程里反复 Parse（每次遍历顺序都可能不同），任何一次顺序不对都会失败。
func TestParseParamsOrderDeterministic(t *testing.T) {
	raw := []byte(`
spec: api-cli/v1
service: { name: s, default_endpoint: b, endpoints: { b: { base_url: http://x, auth: none } } }
resources:
  kv:
    operations:
      get_value:
        method: GET
        path: /kv/{name}/key/{key}
        params:
          key: { in: path, required: true }
          page: { in: query }
          name: { in: path, required: true }
          limit: { in: query }
  obj:
    path: /objects/{objectId}
    operations:
      read_attr:
        method: GET
        path: /attr/{attrId}
        params:
          attrId: { in: path }
          objectId: { in: path }
          fields: { in: query }
`)
	want := map[string][]string{
		"kv/get_value":  {"name", "key", "limit", "page"}, // 路径参数按模板顺序在前，其余按名称
		"obj/read_attr": {"objectId", "attrId", "fields"}, // 资源路径里的占位符排在操作路径里的前面
	}
	got := map[string][]string{}
	for i := 0; i < 60; i++ {
		tr, err := Parse(raw)
		if err != nil {
			t.Fatal(err)
		}
		for key, parts := range map[string][2]string{"kv/get_value": {"kv", "get_value"}, "obj/read_attr": {"obj", "read_attr"}} {
			op := tr.Resources[parts[0]].Operations[parts[1]]
			var names []string
			for _, p := range op.Params {
				names = append(names, p.Name)
			}
			if first, seen := got[key]; seen && !reflect.DeepEqual(first, names) {
				t.Fatalf("第 %d 次 Parse 的参数顺序与之前不同：%v vs %v", i, names, first)
			}
			got[key] = names
		}
	}
	for key, names := range want {
		if !reflect.DeepEqual(got[key], names) {
			t.Fatalf("%s 的参数顺序 = %v，期望 %v", key, got[key], names)
		}
	}
}

func TestOrderParamsKeepsUnknownPathParamsStable(t *testing.T) {
	// 声明了 in:path 但模板里没有对应占位符的参数（清单写错）：不参与路径排序，按名称排在查询参数一起，
	// 相对顺序稳定，不会时前时后。
	params := []tree.Param{{Name: "zeta", In: "path"}, {Name: "id", In: "path"}, {Name: "alpha", In: "query"}, {Name: "beta", In: "path"}}
	var names []string
	for _, p := range orderParams(append([]tree.Param(nil), params...), "/x/{id}") {
		names = append(names, p.Name)
	}
	if want := []string{"id", "alpha", "beta", "zeta"}; !reflect.DeepEqual(names, want) {
		t.Fatalf("orderParams = %v，期望 %v", names, want)
	}
}
