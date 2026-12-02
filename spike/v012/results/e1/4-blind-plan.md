# 看不到代码的规划者写的计划（agy，第 3 轮，逐字）

PLAN

## Summary

完成后，开启 `WAGTAILAPI_USE_FRONTENDCACHE` 并配置好 `WAGTAILAPI_BASE_URL` 与 `WAGTAILFRONTENDCACHE` 的项目，在页面、图片、文档或重定向发生对应变化时，会自动清除对应的 v3 详情接口前端缓存，同时不改变 v2 的现有行为。前端缓存应用自带的 `DummyBackend` 也会修好，可通过 `DummyBackend.urls` 查看清过的地址并用 `DummyBackend.reset()` 清空。设置项参考、v2 到 v3 迁移指南和接口贡献者指南也会同步更新。

### 需要确认的点

所有行为均按你的要求和 v2 现有做法落实，没有需要额外确认的取舍。

## Part v3-frontend-cache
title: 为 v3 接口补齐前端缓存清除、修复 DummyBackend 并更新文档与测试
depends_on: []
review_first: false
### spec
本部分一次性完成四块紧密关联的工作：修复 `DummyBackend`、实现 v3 前端缓存清除与跨应用启动注册、更新三处文档、以及使用 `DummyBackend` 补齐测试。实现时严禁改动 `wagtail/api/v2/apps.py` 与 `wagtail/api/v2/signal_handlers.py`，不新增任何设置项，也不为片段（snippets）、语言（locales）、站点（sites）添加清缓存逻辑。

#### 1. 修复 `DummyBackend`（`wagtail/contrib/frontend_cache/backends/dummy.py`）
- 将清除记录改为类属性：`DummyBackend.urls: list[str] = []`，使每次通过 `get_backends()` 新建后端实例时，清除过的地址仍累计保存在 `DummyBackend.urls` 上。
- 修复构造函数签名：`__init__(self, params=None) -> None`，调用 `super().__init__(params or {})` 以兼容 `wagtail/contrib/frontend_cache/utils.py` 中 `get_backends()` 传入配置字典的调用以及无参构造；构造函数中不再把 `self.urls` 重置为实例属性。
- `purge(self, url: str) -> None` 将 `url` 追加到类属性 `urls`（`type(self).urls.append(url)`）；继承自基类的 `purge_batch(self, urls) -> None` 会逐一调用 `purge`。
- 新增类方法 `@classmethod def reset(cls) -> None`，调用 `cls.urls.clear()` 清空记录。
- 由实现者检查仓库中是否已有引用或测试 `DummyBackend` 的代码，确保其保持兼容。

#### 2. v3 公共清除辅助与页面处理（`wagtail/api/v3/signal_handlers.py`、`wagtail/api/v3/apps.py`）
- 新建 `wagtail/api/v3/signal_handlers.py`，参照 `wagtail/api/v2/signal_handlers.py` 的结构，但不得导入 `wagtail.images`、`wagtail.documents` 或 `wagtail.contrib.redirects`：
  - `purge_v3_url_from_cache(url_name: str, **url_kwargs) -> None`：
    1. 调用 Django `reverse(url_name, kwargs=url_kwargs)` 反查路径；若抛出 `NoReverseMatch`（例如 v3 路由未挂载进 URLconf 或该端点未注册），直接返回，不清除也不报错。
    2. 调用 `wagtail/api/utils.py` 中的 `get_base_url()`，沿用 v2 的拼接方式将 `base_url + path` 交给 `wagtail/contrib/frontend_cache/utils.py` 中的 `purge_url_from_cache()`，保留 `wagtail.contrib.frontend_cache` 现有的 `WAGTAILFRONTENDCACHE` 后端筛选（如 `HOSTNAMES`）与清除机制。
  - `purge_page_from_cache(instance, **kwargs) -> None`：调用 `purge_v3_url_from_cache("wagtailapi_v3:detail_page", page_id=instance.id)`。
  - `register_signal_handlers() -> None`：对 `get_page_models()` 返回的所有页面模型，将 `purge_page_from_cache` 连接到 `page_published` 和 `page_unpublished` 信号（参照 v2；使用不与 v2 冲突的 `dispatch_uid` 或接收器配置，确保与 v2 共存且可重复安全注册）。依赖 `wagtail/signal_handlers.py` 中现有的 `pre_delete_page_unpublish`，删除已发布页面会自动触发 `page_unpublished`，而仅保存草稿未发布不会触发这两个信号。
  - `unregister_signal_handlers() -> None`：对所有页面模型断开 v3 的 `purge_page_from_cache` 连接，不影响 v2 已注册的信号处理函数。
- 更新 `wagtail/api/v3/apps.py` 中的 `WagtailAPIV3AppConfig.ready(self)`：
  - 保留现有的富文本设置检查。
  - 当 `getattr(settings, "WAGTAILAPI_USE_FRONTENDCACHE", False)` 为真时：
    - 若 `apps.is_installed("wagtail.contrib.frontend_cache")` 为真，调用 `wagtail.api.v3.signal_handlers.register_signal_handlers()`。
    - 否则抛出 `ImproperlyConfigured`（报错风格参照 `wagtail/api/v2/apps.py`）。

#### 3. 图片、文档、重定向的 v3 信号处理与启动注册
遵循与 v3 路由一致的归属原则，分别在各自应用的 `api/v3/` 包内新增 `signal_handlers.py`，并由各自应用的 `AppConfig.ready(self)` 启动注册：
- **图片**：`wagtail/images/api/v3/signal_handlers.py` 与 `wagtail/images/apps.py`
  - `purge_image_from_cache(instance, **kwargs) -> None`：若 `kwargs.get("created", False)` 为真则直接返回；否则调用 `purge_v3_url_from_cache("wagtailapi_v3:detail_image", image_id=instance.id)`。
  - `register_signal_handlers() -> None` / `unregister_signal_handlers() -> None`：针对 `get_image_model()` 连接与断开 `post_save` 和 `post_delete` 信号，不与 v2 信号冲突。
  - 在 `wagtail/images/apps.py` 的 `ready(self)` 中保留原有路由注册；当 `getattr(settings, "WAGTAILAPI_USE_FRONTENDCACHE", False)`、`apps.is_installed("wagtail.api.v3")` 与 `apps.is_installed("wagtail.contrib.frontend_cache")` 同时为真时，调用 `wagtail.images.api.v3.signal_handlers.register_signal_handlers()`。
- **文档**：`wagtail/documents/api/v3/signal_handlers.py` 与 `wagtail/documents/apps.py`
  - `purge_document_from_cache(instance, **kwargs) -> None`：若 `kwargs.get("created", False)` 为真则直接返回；否则调用 `purge_v3_url_from_cache("wagtailapi_v3:detail_document", document_id=instance.id)`。
  - `register_signal_handlers() -> None` / `unregister_signal_handlers() -> None`：针对 `get_document_model()` 连接与断开 `post_save` 和 `post_delete` 信号，不与 v2 信号冲突。
  - 在 `wagtail/documents/apps.py` 的 `ready(self)` 中保留原有路由注册；按与图片相同的三项条件调用 `wagtail.documents.api.v3.signal_handlers.register_signal_handlers()`。
- **重定向**：`wagtail/contrib/redirects/api/v3/signal_handlers.py` 与 `wagtail/contrib/redirects/apps.py`
  - `purge_redirect_from_cache(instance, **kwargs) -> None`：若 `kwargs.get("created", False)` 为真则直接返回；否则调用 `purge_v3_url_from_cache("wagtailapi_v3:detail_redirect", redirect_id=instance.id)`。
  - `register_signal_handlers() -> None` / `unregister_signal_handlers() -> None`：针对 `wagtail/contrib/redirects/models.py` 中的 `Redirect` 模型连接与断开 `post_save` 和 `post_delete` 信号。
  - 在 `wagtail/contrib/redirects/apps.py` 的 `ready(self)` 中保留原有路由注册；按与图片相同的三项条件调用 `wagtail.contrib.redirects.api.v3.signal_handlers.register_signal_handlers()`。

说明：在三个应用的 `ready()` 中同时判断 `apps.is_installed("wagtail.contrib.frontend_cache")` 可确保当项目未安装 `frontend_cache` 时，即使这三个应用先于 v3 启动也不会提前出错，而是统一由 `WagtailAPIV3AppConfig.ready()` 抛出 `ImproperlyConfigured`；同时判断 `apps.is_installed("wagtail.api.v3")` 可避免仅使用 v2 的项目注册多余的 v3 信号处理器。

#### 4. 文档更新
- `docs/reference/settings.md`：修改 `WAGTAILAPI_USE_FRONTENDCACHE` 条目，从“仅对 v2 有效”改为对 v2 和 v3 均有效，并明确列出两版分别清除的详情接口地址（v3 包含页面、图片、文档、重定向详情地址，不带查询参数，需配合 `WAGTAILAPI_BASE_URL` 与 `WAGTAILFRONTENDCACHE` 使用）。
- `docs/advanced_topics/api/v3/migration.md`：更新 Frontend cache 对比表格行与高风险/不支持列表中的相关描述，反映 v3 现已通过 `WAGTAILAPI_USE_FRONTENDCACHE` 支持前端缓存清除（且覆盖重定向）。
- `docs/contributing/api_development.md`：新增一段说明，阐述其他 Wagtail 应用的 v3 接口代码应放在各自应用的 `api/v3/` 包中（例如路由和 `signal_handlers.py`），以及各自应用如何在 `AppConfig.ready()` 中将路由与信号处理器注册进来，且 `wagtail.api.v3` 不应反向导入这些应用。

#### 5. 测试补充
- 由实现者按仓库既有测试组织方式（参照 `wagtail/api/v3/tests/base.py`、`wagtail/test/urls.py` 以及 `wagtail/api/v2/tests/test_pages.py`、`test_images.py`、`test_documents.py` 和 `wagtail/contrib/frontend_cache/` 下现有测试）放置新测试。
- 所有新增缓存清除测试均通过 `override_settings` 配置 `WAGTAILFRONTENDCACHE` 使用 `wagtail.contrib.frontend_cache.backends.dummy.DummyBackend`、显式注册与注销对应信号处理器、在测试前后调用 `DummyBackend.reset()`、并用 `captureOnCommitCallbacks(execute=True)` 执行提交回调后检查 `DummyBackend.urls`；禁止 mock HTTP 后端的 `purge`。
- 覆盖场景：
  1. `DummyBackend` 自身测试：可通过 `WAGTAILFRONTENDCACHE` 配置初始化、跨实例累计记录 `purge` 与 `purge_batch` 的地址到 `DummyBackend.urls`、`DummyBackend.reset()` 清空记录。
  2. 设置项与启动检查：`WAGTAILAPI_USE_FRONTENDCACHE` 关闭时不清除任何 v3 地址；开启但未安装 `wagtail.contrib.frontend_cache` 时 `WagtailAPIV3AppConfig.ready()` 抛出 `ImproperlyConfigured`。
  3. 页面：发布、取消发布、删除已发布页面各自仅清除对应的 v3 详情地址（不带查询参数，不含列表/查找地址）；仅保存草稿未发布不清除。
  4. 图片、文档、重定向：新建对象不清除；更新保存已有对象与删除对象各自仅清除对应的 v3 详情地址。
  5. 排除项：片段、语言、站点变更不清除任何 v3 地址。
  6. 未挂载 v3 路由：在未挂载 v3 URL 的 URLconf 下，页面、图片、文档、重定向变更均不清除也不报错。
  7. v2 与 v3 共存：同时注册 v2 和 v3 信号处理器时，页面、图片、文档变更同时清除 v2 和 v3 两边的详情地址。
- 使用仓库标准测试运行方式执行全部新增测试以及 `frontend_cache`、`api.v2`、`api.v3`、`images`、`documents`、`redirects` 的既有测试并确保全部通过。

### checks
- 开启 `WAGTAILAPI_USE_FRONTENDCACHE` 并配置 `WAGTAILAPI_BASE_URL` 与 `WAGTAILFRONTENDCACHE` 后，发布页面、取消发布页面或删除已发布页面时，前端缓存应用会向匹配的后端发送该页面的 v3 详情地址（如 `http://api.example.com/api/v3/pages/<编号>/`）(person: "页面在发布、取消发布的时候清，删除一个已发布的页面也要清。")。
- 仅保存页面草稿而不发布时，不会清除任何 v3 地址 (person: "页面只保存草稿、没有发布的时候不清。")。
- 保存已有图片或删除图片时，前端缓存应用会向匹配的后端发送该图片的 v3 详情地址（如 `http://api.example.com/api/v3/images/<编号>/`）(person: "图片和文档：保存一个已有的对象，或者删除一个对象，就清它的详情地址。")。
- 保存已有文档或删除文档时，前端缓存应用会向匹配的后端发送该文档的 v3 详情地址（如 `http://api.example.com/api/v3/documents/<编号>/`）(person: "图片和文档：保存一个已有的对象，或者删除一个对象，就清它的详情地址。")。
- 保存已有重定向或删除重定向时，前端缓存应用会向匹配的后端发送该重定向的 v3 详情地址（如 `http://api.example.com/api/v3/redirects/<编号>/`）(person: "重定向也要做，规则和图片、文档一样。")。
- 新建图片、文档或重定向对象时，不会清除任何 v3 地址 (person: "新建的对象不清，它的地址还没有被缓存过。")。
- 被清除的每个 v3 地址均仅为对象自身的详情路径且不带查询参数，不会发送列表接口、查找接口或带查询参数的地址 (person: "只清对象自己的详情地址，不带查询参数。列表接口、查找接口、带查询参数的地址都不清。")。
- 片段、语言、站点这三类对象发生保存或删除时，不会清除任何 v3 地址 (person: "片段、语言、站点这三类不做。")。
- 不新增设置项而沿用默认关闭的 `WAGTAILAPI_USE_FRONTENDCACHE`，在其关闭时页面、图片、文档与重定向变更均不会清除任何 v3 地址 (person: "开关沿用现有的 `WAGTAILAPI_USE_FRONTENDCACHE`，不加新的设置项。它默认是关的，关着的时候 v3 的地址一个都不清。")。
- 当 `WAGTAILAPI_USE_FRONTENDCACHE` 为真但未安装 `wagtail.contrib.frontend_cache` 时，项目启动阶段会抛出 `ImproperlyConfigured` (person: "开关开了却没装这个应用，项目启动时就抛 `ImproperlyConfigured`，v2 现在也是这么做的。")。
- 当安装了 v3 应用但未把 v3 接口挂载到 URL 表导致地址反查不到时，页面、图片、文档与重定向变更都会安静跳过、不清缓存也不抛出异常 (person: "有的项目装了 v3 的应用，却没有把 v3 接口挂进自己的地址表。这时候反查不到地址，跳过就行，不清，也不能报错。")。
- 页面的清缓存处理函数放在 v3 接口应用内，图片、文档、重定向的处理函数各自放在自己应用的 v3 接口包内并由各自应用启动时注册，且 v3 接口应用不导入这三个应用 (person: "页面的放在 v3 接口自己的应用里，图片、文档、重定向的各自放在自己应用的 v3 接口包里，由各自的应用在启动时注册。v3 接口的应用不要反过来导入这几个应用，项目不一定都装了它们。")。
- v2 的清缓存代码与行为未被改动，同时安装并启用 v2 和 v3 时，页面、图片、文档变更会同时清除两边的详情地址 (person: "v2 自己的清缓存行为不要动。两个版本都装了、开关也开着的项目，两边的地址都会清，这是预期的。")。
- `DummyBackend` 可通过 `WAGTAILFRONTENDCACHE` 配置正常实例化，多次清除的地址会累计记录在类属性 `DummyBackend.urls` 中，调用类方法 `DummyBackend.reset()` 会将其清空 (person: "把清过的地址记在类上，从 `DummyBackend.urls` 读，再加一个类方法 `DummyBackend.reset()` 用来清空。")。
- 所有新增的清缓存测试都使用 `DummyBackend` 检查被清除的地址，没有任何测试去 mock HTTP 后端的 `purge` 方法 (person: "新测试不要去 mock HTTP 后端的 purge，改用前端缓存应用自带的 DummyBackend 来看清了哪些地址。")。
- 设置项参考中 `WAGTAILAPI_USE_FRONTENDCACHE` 的说明已改为对 v2 和 v3 均有效，并写清会清除的详情接口地址 (person: "设置项参考里 `WAGTAILAPI_USE_FRONTENDCACHE` 的说明现在写的是只对 v2 有效，改成对 v2 和 v3 都有效，并写清楚清哪些地址。")。
- v2 到 v3 迁移指南中关于 v3 不支持清前端缓存的表格与列表说明均已更新为支持 (person: "v2 到 v3 的迁移指南里写着 v3 不支持清前端缓存，也要改。")。
- 接口贡献者指南已新增一段，说明其他应用的 v3 接口代码放在哪里以及如何在启动时注册进来 (person: "接口贡献者指南里补一段，说明别的应用的 v3 接口代码放在哪、怎么注册进来。")。
- 使用仓库现有测试命令运行全部新增测试以及受影响模块（前端缓存、API v2、API v3、图片、文档、重定向）的既有测试均通过 (person: "现有的测试都要通过。")。
