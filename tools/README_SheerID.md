# SheerID 自动验证集成说明

## 功能概述

在 `auto.py` 脚本中集成了 SheerID 自动验证功能，通过 `batch.1key.me` API 实现：

1. **Phase1**：登录 Google → 获取 SheerID URL → **自动调用 API 验证**
2. **Phase2**：学生验证/绑卡

原本需要人工手动操作验证的步骤，现在改为自动调用 API 完成。

## 工作流程

### Phase1（含自动验证）

```
1. 登录 Google 账号
2. 访问学生优惠页面，获取 SheerID URL
3. 从 URL 提取 verificationId
4. 调用 batch.1key.me API 进行验证
   - POST /api/batch → 获取初始结果
   - 如果状态为 pending，则轮询 POST /api/check-status
   - 最多轮询 60 次（3 秒间隔）= 3 分钟超时
5. 验证成功 → 继续 Phase2
   验证失败 → 重试整个 Phase1（包括重新获取 URL）
```

### Phase2（绑卡）

与原流程一致，进行学生验证和信用卡绑定。

## 配置说明

### 环境变量（`.env` 文件）

```bash
# SheerID 自动验证 API
# 用于绕过 captcha，如果留空可能需要手动处理 captcha
SHEERID_API_KEY=your_api_key_here

# 自动化重试配置
AUTO_RETRY_MAX=3           # 最大重试次数
AUTO_RETRY_DELAY_S=3       # 初始重试延迟（秒）
AUTO_RETRY_BACKOFF=1.6     # 延迟倍增系数
AUTO_DEBUG=0               # 调试模式：1=开启，0=关闭
AUTO_STEP=0                # 单步调试：1=开启（每个关键步骤回车继续），0=关闭（默认）

# curl 兜底方案配置（用于 SSE 和状态检查）
SHEERID_CURL_NO_PROXY=1    # 使用 curl 时绕过代理：1=开启，0=关闭
SHEERID_PREFER_CURL=0      # 优先使用 curl 请求：1=开启，0=关闭（macOS Python/LibreSSL TLS 不兼容时建议开启）

# CSRF/Cookie 手动注入（一般不需要，获取失败时再用）
SHEERID_CSRF_TOKEN=
SHEERID_COOKIE=
```

### API Key 获取

从 `batch.1key.me` 获取 API key 并填入 `SHEERID_API_KEY`。

## 超时设置

### SheerID 验证超时

- **轮询次数**：160 次
- **轮询间隔**：3 秒
- **总超时**：约 8 分钟

### HTTP 请求超时

- **批量验证请求**：120 秒
- **状态检查请求**：30 秒

### CSRF Token

- **自动获取**：脚本会先请求 `https://batch.1key.me/`，从 HTML 里提取 `window.CSRF_TOKEN`，并复用同一会话 Cookie 再去 POST
- **刷新策略**：长时间运行时会定期刷新（默认 30 分钟）
- **手动注入（可选）**：可设置 `SHEERID_CSRF_TOKEN`、`SHEERID_COOKIE`（从浏览器复制）进行救急

## 重试机制

### 整体重试逻辑

如果 SheerID 验证失败，会触发 `_retry` 机制，重新执行整个 Phase1：

1. 重新接管浏览器
2. 重新登录 Google
3. 重新获取 SheerID URL
4. 重新调用 API 验证

默认最多重试 3 次（可通过 `AUTO_RETRY_MAX` 配置）。

### 重试延迟

采用指数退避策略：
- 第 1 次重试：等待 3 秒
- 第 2 次重试：等待 3 * 1.6 = 4.8 秒
- 第 3 次重试：等待 4.8 * 1.6 = 7.68 秒

## 使用示例

### 完整流程（auto.py）

```bash
cd /Users/itzhan/Desktop/我的项目/codexProxy/proxy-server/scripts/gemini
python auto.py
```

### 独立测试单个 URL（test_sheerid.py）

**推荐：在运行完整流程前，先用测试脚本验证 URL 是否能成功**

```bash
# 方式 1：命令行参数
python test_sheerid.py "https://services.sheerid.com/verify/67c8c14f5f17a83b745e3f82/?verificationId=6965b98d6ec7971841c81943"

# 方式 2：交互式输入
python test_sheerid.py
# 然后输入 URL

# 从文件读取 URL 测试
cat data/url.txt | head -1 | xargs python test_sheerid.py
```

测试脚本会显示：
- ✅ 每个步骤的执行情况
- ⏱️ 实时轮询进度
- 📊 详细的错误信息（如果失败）
- 📝 完整的 JSON 响应

### 调试模式

```bash
# 编辑 .env 文件
AUTO_DEBUG=1
AUTO_STEP=1

# 运行脚本
python auto.py
```

调试模式会输出详细日志：
```
[SheerID] 提取 verificationId: 6965b98d6ec7971841c81943
[SheerID] 获取 CSRF token 成功: 1768274421.d04ad1ff...
[SheerID] 发送验证请求: verificationIds=['6965b98d6ec7971841c81943']
[SheerID] 收到结果: pending - Verification pending
[SheerID] pending 状态，开始轮询（最多 160 次）...
[SheerID] 轮询 1/160...
[SheerID] 状态: success - Verification completed
```

## 错误处理

### 常见错误

1. **无法提取 verificationId**
   - 原因：URL 格式不正确
   - 解决：检查 `apply_student_offer_get_url` 是否获取了正确的 URL

2. **获取 CSRF token 失败**
   - 原因：无法访问 `https://batch.1key.me/` 或页面结构变化导致提取失败
   - 解决：
     - 先用 `curl https://batch.1key.me/` 检查页面是否正常返回并包含 `CSRF_TOKEN`
     - 必要时设置 `SHEERID_CSRF_TOKEN`、`SHEERID_COOKIE`（同一次打开页面获取的配对值）

3. **验证超时（pending 状态持续过久）**
   - 原因：SheerID 处理时间过长（超过 8 分钟）
   - 解决：会触发重试，重新获取 URL 和验证

4. **验证失败**
   - 原因：账号不符合学生资格、API key 无效、CSRF token 过期等
   - 解决：
     - 检查账号资格
     - 验证 API key 配置
     - 如遇 CSRF 相关错误，优先确认脚本能正常 GET 首页并提取 token

5. **requests SSE 失败，尝试 curl 兜底**
   - 原因：Python requests 因 TLS/SSL 或代理问题无法读取 SSE
   - 解决：脚本会自动使用 curl 继续，无需手动干预

### 错误日志示例

**完整流程错误（含详细信息）：**
```
[重试] [0] 验证 SheerID URL（1/3）err=SheerID 验证失败: 未收到验证结果（SSE 未返回包含 currentStep/verificationId 的 data 事件） [expected_total=1, actual_results=0]
[0] Phase1 失败：test@gmail.com err=步骤多次重试仍失败：[0] 验证 SheerID URL
```

**测试脚本输出示例（成功）：**
```
======================================================================
SheerID URL 验证测试
======================================================================
URL: https://services.sheerid.com/verify/.../
API Key: 已设置
调试模式: 开启
======================================================================

步骤 1：提取 verification ID...
✅ 成功：6965b98d6ec7971841c81943

步骤 2：检查 CSRF token...
✅ 获取并使用 token: 1768274421.d04ad1ff6bb856d8...

步骤 3：执行验证（最多等待 8 分钟）...
----------------------------------------------------------------------
[SheerID] 获取 CSRF token 成功: 1768274421.d04ad1ff...
[SheerID] 发送验证请求: verificationIds=['6965b98d6ec7971841c81943']
[SheerID] 收到结果: pending - Verification pending
[SheerID] pending 状态，开始轮询（最多 160 次）...
[SheerID] 状态: success - Verification completed
----------------------------------------------------------------------

======================================================================
验证结果
======================================================================
✅ 验证成功！

详细信息：
{
  "verificationId": "6965b98d6ec7971841c81943",
  "currentStep": "success",
  "message": "Verification completed successfully"
}
======================================================================
```

**测试脚本输出示例（失败）：**
```
❌ 验证失败

错误信息：
  错误: 未收到验证结果（SSE 未返回包含 currentStep/verificationId 的 data 事件） [expected_total=1, actual_results=0]
  原始响应预览: data: {"total":1}
data: [DONE]...

完整响应：
{
  "error": "未收到验证结果...",
  "raw_text": "data: {\"total\":1}\ndata: [DONE]\n"
}
```

## 与原流程的区别

### 原流程

```
Phase1: 登录 → 获取 URL → 写入文件
↓
[人工操作] 手动访问 URL，完成验证
↓
Phase2: 绑卡
```

### 新流程

```
Phase1: 登录 → 获取 URL → 自动 API 验证 → 写入文件
↓
[无需人工] 验证已自动完成
↓
Phase2: 绑卡
```

## 性能优化

- **并发处理**：多个账号的 SheerID 验证可并发执行
- **连接复用**：使用 `requests.Session` 复用 HTTP 连接
- **智能轮询**：pending 状态自动轮询，无需人工干预
- **失败重试**：验证失败自动重试，提高成功率
- **自动 Token**：CSRF token 自动获取并定期刷新，避免手动维护
- **双重兜底**：requests 失败时自动切换到 curl，提高可靠性

## 文件说明

- `sheerid_verifier.py`：SheerID 验证核心模块
- `auto.py`：主自动化脚本（已集成验证功能）
- `test_sheerid.py`：独立测试脚本（测试单个 URL）
- `.env`：环境变量配置
- `README_SheerID.md`：本说明文档

## 注意事项

1. **API key 保密**：不要将 `.env` 文件提交到版本控制
2. **网络稳定性**：确保运行环境网络稳定，避免超时
3. **账号资格**：SheerID 验证需要账号符合学生资格要求
4. **并发限制**：batch.1key.me 单次最多支持 5 个 verificationId
5. **curl 依赖**：系统需要安装 curl（用于兜底方案）
6. **代理设置**：默认绕过系统代理，如需使用代理设置 `SHEERID_CURL_NO_PROXY=0`
7. **手动注入（可选）**：少数情况下 CSRF 与 Cookie 强绑定，可设置 `SHEERID_CSRF_TOKEN`、`SHEERID_COOKIE`（从浏览器复制）救急

## 故障排查

### 1. 使用测试脚本快速诊断

```bash
# 最推荐的方式：使用独立测试脚本
python test_sheerid.py "your_sheerid_url"
```

测试脚本会显示每一步的详细信息，帮助快速定位问题。

### 2. 开启调试模式

```bash
# .env 文件中设置
AUTO_DEBUG=1

# 运行完整流程
python auto.py
```

### 3. 手动测试验证（Python）

```python
from sheerid_verifier import SheerIDVerifier

verifier = SheerIDVerifier(api_key="your_api_key", debug=True)
success, result = verifier.verify_url("your_sheerid_url")
print(f"成功: {success}, 结果: {result}")
```

### 4. 分析错误信息

现在错误日志会包含详细信息：
- `expected_total`: SSE 预期返回的结果数量
- `actual_results`: 实际收到的结果数量
- `raw_text`: 原始响应文本预览（前 500 字符）
- `currentStep`: 当前验证步骤
- `message`: 具体错误消息

### 检查 API 可用性

```bash
curl https://batch.1key.me/
```

应返回 HTML 页面且包含 `CSRF_TOKEN`。
