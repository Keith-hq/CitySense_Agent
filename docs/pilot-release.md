# CitySense 试点部署与验证

本地试点入口为 [CitySense](http://127.0.0.1:8000/)。访客可查询公开信息，各角色的账号由运行负责人开通。服务端根据登录会话校验权限，操作记录使用账号名区分。

| 角色 | 权限 |
| --- | --- |
| 市民 `citizen` | 提交报修、查自己的处理进度、按请求补充资料 |
| 运营 `operator` | 查看徐汇事件及报修、调查、接管、执行获批方案、现场核验结案 |
| 审批 `reviewer` | 阅读审查所需的证据和方案，批准、驳回或提交修改版。本人修改的版本由另一位审批员批准 |
| 管理 `admin` | 配置数据源、规则和动作工具 |

## 开通账号

在 `CitySense_MVP` 目录的 PowerShell 窗口执行下列命令。示例账号名可替换成实际工作人员用户名。命令会在终端提示本人设置密码。

```powershell
python .\staff_accounts.py set xh-citizen citizen
python .\staff_accounts.py set xh-operator operator
python .\staff_accounts.py set xh-reviewer reviewer
python .\staff_accounts.py set xh-admin admin
```

服务使用自定义数据库时，将同一个绝对路径设置给 `CITYSENSE_DB_PATH`，或把 `--db 路径` 放在子命令前。用 `python .\staff_accounts.py list` 查看账号状态，用 `python .\staff_accounts.py disable xh-operator` 停用账号。重置和停用都会废止已有会话。正式试点如需组织身份源、统一撤权或多因素认证，仍需配置组织账号体系。

`启动网站.bat` 默认使用账号登录。`启动课程演示.bat` 以本机演示库启动，可在演示中切换角色。此前没有账号归属的报修仍可在市民登录后按原跟踪编号查询。

## 本地模型运行

规划器使用固定版本的 Qwen2.5-0.5B-Instruct，从结构化观测选择下一项只读核验。应用保存证据引用和复核结果。报修原文和工作人员账号留在业务服务内，批准和执行由授权工作人员完成。

本机标准启动脚本发现已安装权重时会同时启动规划器。新机器先安装 `torch`、`transformers`、`huggingface-hub` 和 `safetensors`，下载模型一次后可离线运行。

```powershell
python -c "from huggingface_hub import snapshot_download; snapshot_download('Qwen/Qwen2.5-0.5B-Instruct', revision='7ae557604adf67be50417f59c2c2f167def9a775', allow_patterns=['*.json','*.safetensors','*.txt','LICENSE'])"
python .\planner_runtime.py
```

在另一个终端启用规划，然后启动主应用。

```powershell
$env:CITYSENSE_LOCAL_PLANNER = '1'
.\start.ps1
```

模型进程监听本机端口 8092。主应用通过本地连接提交最多六条结构化记录，模型调用一次并只选择一个已允许的核验项。模型或数据源不可用时，规则调查与人工审批仍可继续。 [Qwen 模型来源与许可证](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct)

运营详情的「原因核验」展示支持候选解释的证据编号，例如与空气质量异常相近时段的弱风，或与通行异常相近时段的降雨。候选线索需同区且与触发观测相差不超过 30 分钟。弱风阈值 2 米/秒仅用于筛选线索。运营人员可凭现场或主管部门记录提交核验结果、记录编号和判断依据。核验记录绑定调查版本并进入审计。演示角色和模拟触发的记录带演练标记。

## 站内实时数据配置

停车余位和场馆数据继续使用 `CITYSENSE_FACILITY_FEED_URL` 与可选的 `CITYSENSE_FACILITY_FEED_TOKEN`。设施记录使用 `facilities` 数组及 `district`、`kind`、`name`、`available`、`updated_at`。若场馆返回可预约时段，补充带时区的 `slot_start` 与 `slot_end`。当前使用量对应不带时段的记录，两种口径在页面上分开显示。徐汇区 10 分钟内的记录可见，零余位明确显示「暂无空位」。

公交实时到站使用 `CITYSENSE_TRANSIT_FEED_URL` 与可选的 `CITYSENSE_TRANSIT_FEED_TOKEN`。配置由获授权的服务端提供，接口为 HTTPS GET，返回 JSON 对象及 `arrivals` 数组。每条记录含 `district`（徐汇区）、`line`（例如 43路）、`stop`、`direction`、`arrival_at` 和 `updated_at`。时间字段均为带时区的 ISO 8601，来源更新时间超过两分钟或到站时间已过的记录会被过滤。随申行接口凭据及响应映射由数据对接服务管理。 [随申行到站接口](https://open-web.shmaas.cn/docs/public-traffic/%E6%9F%A5%E8%AF%A2%E5%85%AC%E4%BA%A4%E5%88%B0%E7%AB%99%E8%AF%A6%E6%83%85/)

本机应用在对应查询缺少授权数据时可从动态数据桩返回结果，工作人员和课程启动方式共用此逻辑。`CITYSENSE_SERVICE_STUB=0` 可关闭。设置 `CITYSENSE_PUBLIC_ORIGIN` 的部署默认关闭数据桩。接口用 `simulated_topics` 记录模拟主题，用 `live_coverage` 记录实时覆盖，验收脚本读取后者。

## 手机端发布

手机端采用可安装 Web 应用，复用现有市民页面和后台。在组织管理的 HTTPS 域名和部署主机发布后，Android Chrome 可从页面或浏览器菜单安装，iPhone 可从 Safari 的分享菜单添加至主屏幕。断网时展示连接提示。浏览器只预缓存离线页和样式，业务接口保持联网读取。 [安装条件](https://developer.mozilla.org/en-US/docs/Web/Progressive_web_apps/Guides/Making_PWAs_installable)

以下以 HTTPS 反向代理为例。将示例域名替换成已获准使用的试点域名，后端保持 `127.0.0.1:8000`，只把 HTTPS 入口对批准的试点范围开放。

```powershell
$env:CITYSENSE_PUBLIC_ORIGIN = 'https://citysense.example.org'
.\start.ps1
```

```caddyfile
citysense.example.org {
    reverse_proxy 127.0.0.1:8000
}
```

实际域名、TLS 部署和手机真机验收需要试点发布环境。当前可验证的是本机安装条件、离线提示和手机尺寸交互。应用商店及微信小程序各有独立发布流程。

## 性能验收复现

运行在新建的合成数据库上。脚本会写入测试报修和模拟观测，压测端口和数据库须使用独立环境。

```powershell
python tests/pilot_load.py prepare --db $env:TEMP\citysense-acceptance.sqlite3
```

启动独立服务时，使用该数据库、端口 8016、`CITYSENSE_POLL_SECONDS=0`，且将 `CITYSENSE_AMAP_KEY` 留空。HTTP 脚本运行时会提示输入验收市民的密码。Chrome 需要本机 Playwright，模型验收需先启动本地规划器。

```powershell
python .\staff_accounts.py --db $env:TEMP\citysense-acceptance.sqlite3 set load-citizen citizen
python tests/pilot_load.py load --db $env:TEMP\citysense-acceptance.sqlite3 --output http-results.json
node tests/pilot_browser.cjs
python tests/pilot_model.py --cases 100 --output model-results.json
```

验收将 HTTP 时延、页面可见时延和模型任务时延分开记录。合成样本用于试点容量和流程验证。真实供应商配额、现场告警质量及公网延迟须在获授权的环境中测量。具体结果见[本机试点性能验收](pilot-performance.md)。

## 试点上线前检查

在已获准访问的工作人员实例上运行以下只读检查。命令验证健康状态、工作人员模式、每类查询的站内实时返回次数和 P95，结果写入 JSON。配置公交试点线路后，可用 `--bus-query` 指定实际覆盖的站点和方向。

```powershell
python tests/pilot_acceptance.py --url https://citysense.example.org --samples 10 --bus-query "43路公交徐家汇站到站" --output pilot-results.json
```

脚本使用系统信任的 HTTPS 证书校验。回环地址可用来记录本机实测，`ready_for_field_validation` 保持为 `false`。该字段为 `true` 表示机器检查达到进入现场核验的条件。试点负责人还需记录真机型号、网络及访问结果，抽取现场事件核对根因和处置回执，并在有标注的案例上验收告警准确率。此前的本机负载测试可作为对照。
