# 高德 Web 服务

在技能根目录将 `.env.example` 复制为 `.env`，填入高德 **Web 服务** Key，例如 `AMAP_API_KEY=你的密钥`。文件与 `SKILL.md` 同级。脚本优先使用非空环境变量 `AMAP_API_KEY`，否则读取该文件。支持单行明文、单双引号和行尾注释，不执行命令或变量展开。修改后下次调用即生效。

用 `python3 scripts/amap.py --check` 检查配置。只报告是否读到值，不验证权限。不要向对话输出文件内容。文件已加入 Git 忽略规则，手动复制或使用 `getskill -c` 时仍可能被一起复制。缺少密钥时仍可走[网页核验](browser.md)，不要从上游 HTML、历史或浏览器配置提取密钥。

用标准输入传入一个 JSON 对象，避免把地点或密钥放到命令行参数里。不要把网页原文拼成 shell 命令。以下均为示例输入，坐标仅示范格式。

```bash
python3 scripts/amap.py <<'JSON'
{"action":"text","city":"北京市","keywords":"国家图书馆","size":5}
JSON
```

| action | 输入与用途 |
| --- | --- |
| geo | `{"action":"geo","city":"北京市","address":"海淀区中关村南大街33号"}`，查结构化地址 |
| text | 搜名称或类别。地标、小区、车站优先用 text。多条结果先查行政区、出入口和地址，勿直接取首条 |
| around | `{"action":"around","city":"北京市","location":"116.32,39.94","radius":1000,"keywords":"超市"}` |
| route | `{"action":"route","origin":"116.32,39.94","location":"116.35,39.91","mode":"walking"}`，location 为目的地 |
| compare | 见下方，按候选起点 × 目的地计算，单批最多 24 对 |

- 坐标统一使用高德 GCJ-02 经度、纬度，最多六位小数。核对来源坐标系。地理编码返回区县级中心点时，不宜用于门到门比较。
- text 和 around 指定城市，`keywords` 或 `types` 选一，后者用六位分类码。radius 单位米，默认 1000。每页 size 1–25，page 从 1 起。按 POI ID 去重，必要时查下一页。第一页条数不能代表区域设施总数。比较配套时，统一半径和类别，优先比较各类别最近可达点。
- mode 默认 transit，要求 city，跨城补目的城市 cityd。公交可传当地时间 departure，格式为 `YYYY-MM-DD HH:MM`。其余可选 walking、bicycling、driving，不使用预设高峰倍率。反向行程要交换起终点重新查。
- 返回有效方案中耗时最短的一条，seconds 为秒，distance_m 为米。公交另列换乘、步行和单程票价。lines 仅取各公交段首个线路名称，火车等混合交通需复核。缺失字段为未知；接口估时不代表实测或准点承诺。

## 多地点比较

```json
{
  "action": "compare", "city": "北京市",
  "origins": [
    {"name": "甲", "location": "116.32,39.94"},
    {"name": "乙", "location": "116.34,39.93"}
  ],
  "targets": [
    {"name": "目的地A", "location": "116.35,39.91", "mode": "transit", "weight": 2, "max_minutes": 45},
    {"name": "目的地B", "location": "116.33,39.95", "mode": "bicycling", "weight": 1, "max_minutes": 30}
  ]
}
```

权重为 1–10 整数，默认等权。加权分钟数为各路线耗时乘权重之和除以总权重再除以 60。任一路线超限则 eligible 为 false。任一路线缺失则不算均值，先补查再决策。按用户指定的上限筛选，注明未覆盖的时间和交通方式。

## 故障处理

- `empty` 表示未取到可用记录，先检查坐标、地名、出发时间与范围。可尝试一个更准确的名称或用户接受的替代方式。没有结果不等于没有设施。
- `partial` 逐项检查 routes。请求失败时整批返回 error，不能把失败当作零耗时。只在单次执行内复用相同请求，网络错误及 502/503/504 最多重试一次。
- `amap_数字` 按[官方错误码](https://lbs.amap.com/api/webservice/guide/tools/info)核对权限或配额，暂停该接口。避免打印完整请求、回显密钥或自行切换账号。
- 核对参数见[地理编码](https://lbs.amap.com/api/webservice/guide/api/georegeo)、[POI 搜索 2.0](https://lbs.amap.com/api/webservice/guide/api-advanced/newpoisearch)、[公交路线](https://lbs.amap.com/api/webservice/guide/api/direction)、[步行、骑行与驾车](https://lbs.amap.com/api/webservice/guide/api/newroute)。
