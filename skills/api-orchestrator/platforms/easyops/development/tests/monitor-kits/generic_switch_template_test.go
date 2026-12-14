package monitor_kits

import (
	"bytes"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"text/template"
)

func TestGenericSwitchPortFallback(testContext *testing.T) {
	content, err := os.ReadFile("../../monitor-kits/generic-switch-monitoring/config.template.yaml")
	if err != nil {
		testContext.Fatal(err)
	}
	parsed, err := template.New("switch").Funcs(template.FuncMap{"add1": func(value int) int { return value + 1 }}).Parse(string(content))
	if err != nil {
		testContext.Fatal(err)
	}
	cases := []struct {
		name string
		port interface{}
		want string
	}{
		{"null", "null", "161"}, {"nil", nil, "161"}, {"empty", "", "161"},
		{"default", "161", "161"}, {"custom", "1161", "1161"}, {"number", 1161, "1161"},
		{"invalid", "invalid", "invalid"},
	}
	for _, brand := range []string{"Cisco", "Huawei", "H3C", "VRP", "Gigamon", "Ruijie", "Digital China", "unknown"} {
		for _, testCase := range cases {
			testContext.Run(brand+"/"+testCase.name, func(testContext *testing.T) {
				params := map[string]interface{}{"snmpIp": "192.0.2.10", "snmpPort": testCase.port, "brand": brand, "interface_names": []string{"Ethernet1", "Ethernet2"}}
				var rendered bytes.Buffer
				if err := parsed.Execute(&rendered, params); err != nil {
					testContext.Fatal(err)
				}
				want := fmt.Sprintf(`hosts: [ "192.0.2.10:%s" ]`, testCase.want)
				if !strings.Contains(rendered.String(), want) {
					testContext.Fatalf("未生成预期的目标 %s", want)
				}
			})
		}
	}
	var missing bytes.Buffer
	if err := parsed.Execute(&missing, map[string]interface{}{"snmpIp": "192.0.2.10", "brand": "H3C", "interface_names": []string{}}); err != nil {
		testContext.Fatal(err)
	}
	if !strings.Contains(missing.String(), `hosts: [ "192.0.2.10:161" ]`) {
		testContext.Fatal("缺失端口未降级为161")
	}
}

// 1.2.0 对齐 Zabbix 新增的指标：所有品牌共用的接口丢包数、双工状态、STP 拓扑变化次数，
// 以及只在 H3C / Huawei 分支采集的光模块收发功率（OID 取自现网 Zabbix 模板）。
// 按品牌断言 OID 与指标名的归属；设置 GENERIC_SWITCH_RENDER_DIR 时把各品牌渲染结果落盘，
// 供 Python 测试用 PyYAML 复核（go test 本身不带 YAML 库）。
func TestGenericSwitchZabbixAdditions(testContext *testing.T) {
	content, err := os.ReadFile("../../monitor-kits/generic-switch-monitoring/config.template.yaml")
	if err != nil {
		testContext.Fatal(err)
	}
	parsed, err := template.New("switch").Funcs(template.FuncMap{"add1": func(value int) int { return value + 1 }}).Parse(string(content))
	if err != nil {
		testContext.Fatal(err)
	}
	commonWalk := []string{
		"1.3.6.1.2.1.2.2.1.13",    // ifInDiscards
		"1.3.6.1.2.1.2.2.1.19",    // ifOutDiscards
		"1.3.6.1.2.1.10.7.2.1.19", // dot3StatsDuplexStatus
		"1.3.6.1.2.1.17.2.4.0",    // stpTopChanges
	}
	commonMetrics := []string{"device_ifindiscards", "device_ifoutdiscards", "device_ifduplexstatus", "stp_topchanges"}
	h3cOnly := []string{
		"1.3.6.1.4.1.25506.2.70.1.1.1.9",    // H3C 接收光功率
		"1.3.6.1.4.1.25506.2.70.1.1.1.12",   // H3C 发送光功率
		"1.3.6.1.4.1.2011.10.2.70.1.1.1.9",  // H3C 旧版本接收光功率
		"1.3.6.1.4.1.2011.10.2.70.1.1.1.12", // H3C 旧版本发送光功率
		"device_ifrxpower_legacy",
		"device_iftxpower_legacy",
	}
	huaweiOnly := []string{
		"1.3.6.1.4.1.2011.5.25.31.1.1.3.1.8", // Huawei 接收光功率
		"1.3.6.1.4.1.2011.5.25.31.1.1.3.1.9", // Huawei 发送光功率
	}
	renderDir := os.Getenv("GENERIC_SWITCH_RENDER_DIR")
	for _, brand := range []string{"Cisco", "Huawei", "H3C", "VRP", "Gigamon", "Ruijie", "Digital China", "unknown"} {
		var rendered bytes.Buffer
		params := map[string]interface{}{"snmpIp": "192.0.2.10", "snmpPort": "161", "brand": brand, "interface_names": []string{"Ethernet1", "Ethernet2"}}
		if err := parsed.Execute(&rendered, params); err != nil {
			testContext.Fatal(err)
		}
		text := rendered.String()
		for _, want := range append(append([]string{}, commonWalk...), commonMetrics...) {
			if !strings.Contains(text, want) {
				testContext.Errorf("%s 缺少应有的 OID/指标 %s", brand, want)
			}
		}
		for _, want := range h3cOnly {
			if got := strings.Contains(text, want); got != (brand == "H3C") {
				testContext.Errorf("%s 的 H3C 专属项 %s 出现=%v，应为 %v", brand, want, got, brand == "H3C")
			}
		}
		for _, want := range huaweiOnly {
			if got := strings.Contains(text, want); got != (brand == "Huawei") {
				testContext.Errorf("%s 的 Huawei 专属项 %s 出现=%v，应为 %v", brand, want, got, brand == "Huawei")
			}
		}
		for _, want := range []string{"device_ifrxpower", "device_iftxpower"} {
			expected := 0
			if brand == "H3C" || brand == "Huawei" {
				expected = 1
			}
			if got := strings.Count(text, "    - name: "+want+"\n"); got != expected {
				testContext.Errorf("%s 的光功率指标 %s 定义数=%d，应为 %d", brand, want, got, expected)
			}
		}
		// 1.2.2：每个品牌都带端口运行状态过滤器（双工与光功率只保留 link up 的端口）。
		// 温度值过滤器（排除占位值 65535）按品牌给，逐品牌的 OID/targets/values 由 Python 测试用渲染结果核对。
		for _, want := range []string{"# 端口运行状态过滤器", `- oid:  "1.3.6.1.2.1.2.2.1.8"`, `        - "1.3.6.1.2.1.10.7.2.1.19"`, `        - "^1$"`} {
			if !strings.Contains(text, want) {
				testContext.Errorf("%s 缺少端口运行状态过滤器的 %q", brand, want)
			}
		}
		if renderDir != "" {
			if err := os.WriteFile(filepath.Join(renderDir, brand+".yaml"), rendered.Bytes(), 0o644); err != nil {
				testContext.Fatal(err)
			}
		}
	}
}
