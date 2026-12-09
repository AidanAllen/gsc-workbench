# GSC 源码级字段映射与计算公式核查报告

## 核查方法（登录网站抓源码）
1. SSO 登录 GSC → 抓业务 SPA `index.html`
2. 提取 SystemJS manifest → 下载全部前端 JS（45 个）
3. 全 JS 搜索 UDEC/LARGEAREA/扣点等关键词 → **前端 JS 无业务字段**（低代码平台）
4. 从 JS 挖到表单元数据接口 `/api/fastdweb/runtime/v1.0/MobileForm/getAll?styleId=6db5f9d8...`
5. 调用接口拿到磅单表单完整设计 JSON（65KB，140 字段）→ **权威字段定义**
6. 从表单 `LinkInfo` 挖到业务脚本 → 确认公式在后端计算
7. 用 55 笔扣点非零样本 + GSC 原始数据交叉验证

## 权威字段定义（来自 GSC 表单设计 JSON，ControlConfig.label）

### 扣点"值"字段（结算口径，进对账单）
| 字段 | 官方 label | 段位说明 |
|---|---|---|
| UDEC11 | 过大片扣点 | 松木类 |
| UDEC12 | 木屑/碎末扣点 | 一段（另有 UDEC13 二段）|
| UDEC13 | (木屑/碎末扣点二段) | 二段 |
| UDEC14 | 树皮/树枝扣点 | 一段（另有 UDEC15 二段）|
| UDEC15 | (树皮/树枝扣点二段) | 二段 |
| UDEC16 | 木节扣点 | |
| UDEC17 | 腐材扣点 | |
| UDEC18 | 杂物扣点 | |
| UDEC19 | 杂物个数扣点 | |
| UDEC20 | 非合约木片扣点 | |
| UDEC22 | 过大片扣点 | 杂木/竹类 |
| UDEC21 | 超大片扣点 | |
| UDEC25 | 竹节扣点 | 竹类 |
| UDEC26 | 废竹料扣点 | 竹类 |
| UDEC27 | 杂物扣点 | 竹类 |
| UDEC28 | 外形杂质扣点 | |

### 扣点"率"字段（质检参考，不进结算）
LARGEAREA=过大片、BARK=树皮、INEPTMATERIAL=腐材、BAMBOOCHIPS=杂木片、
BAMBOOJOINT=竹节、SHAVINGS=竹屑、BITSOFWOOD=木屑、SUNDRIES=杂物、IMPURITYOTHER=杂质

### 其他关键字段
- NETWEIGHT = 净重（司磅重量），UDEC3 = 结算重量，UDEC4 = 结算金额
- UDEC1 = 杂物个数（量），UDEC2 = 非针叶木木片（量）——注意：是"量"不是"扣点"
- TOTALDEDUCTIONPOINTS = 总扣点，MOISTURE = 水分，QUALIFIEDPROPORTION = 合格比例

## 数据交叉验证结果（55 笔扣点非零样本 vs 基准对账单）
- 非合约木片 = UDEC2：55/55 ✓（历史数据口径）
- 木屑 = UDEC12：55/55 ✓
- 树皮 = UDEC14：55/55 ✓
- 腐材 = UDEC17：55/55 ✓
- 杂物 = UDEC18：55/55 ✓
- 司磅重量 = NETWEIGHT：56/56 ✓
- 计算公式 **结算重量 = 司磅重量 ×(1 − 总扣点/100)**：56/56 ✓

## 发现的问题（当前实现与源码不符）
1. **过大片**：当前映射 UDEC1（官方=杂物个数，量），源码应为 **UDEC11**（过大片扣点）
2. **木节**：当前映射 UDEC5（无 label），源码应为 **UDEC16**（木节扣点）
3. **非合约木片**：历史口径 UDEC2（量）验证通过；但 12 月新数据出现 UDEC20（非合约木片扣点），平台疑似改版
4. **杂物个数**：当前 UDEC6（无 label），源码应为 UDEC19（杂物个数扣点）
5. 一/二段问题：UDEC12/13、UDEC14/15 存在分段，当前只取一段

### 为何历史验证"全对"却仍有错
11 月基准对账单里"过大片""木节"两列**恒为 0**，UDEC1/UDEC11、UDEC5/UDEC16 全为 0，
无法区分——掩盖了映射错误。12 月新数据 UDEC11=1.75、UDEC20=2.19 等开始非零，错误才会暴露。

## 建议
- 过大片：优先 UDEC11，回退 UDEC22，再回退旧 deduct2
- 木节：优先 UDEC16，回退旧 deduct4
- 非合约木片：优先 UDEC20（若非零），否则 UDEC2（历史兼容）
- 杂物个数：优先 UDEC19，回退旧 deduct6
