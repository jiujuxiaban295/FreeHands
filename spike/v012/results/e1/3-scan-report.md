# 验收者的代码扫描报告（Codex，逐字）

## A. What the person asked

- **P1**：“v3 也有同样的能力，做法照 v2 的来，把地址换成 v3 的。”
- **P2**：“`WAGTAILAPI_BASE_URL` 加上这个对象在 v3 里的详情接口路径，路径和 v2 一样用地址反查得到”；使用该功能“必须设 `WAGTAILAPI_BASE_URL`”。
- **P3**：示例地址分别是“`/api/v3/pages/<编号>/`”“`/api/v3/images/<编号>/`”“`/api/v3/documents/<编号>/`”“`/api/v3/redirects/<编号>/`”。
- **P4**：“清的动作交给前端缓存应用现成的清除功能去做”，由 `WAGTAILFRONTENDCACHE` 配置的后端接收地址。
- **P5**：沿用 `WAGTAILAPI_USE_FRONTENDCACHE`，“不加新的设置项”；默认关闭，关闭时“v3 的地址一个都不清”。
- **P6**：开关开启但未安装 `wagtail.contrib.frontend_cache` 时，“项目启动时就抛 `ImproperlyConfigured`”。
- **P7**：页面“发布、取消发布的时候清”，删除已发布页面也清；“只保存草稿、没有发布的时候不清”。
- **P8**：图片、文档和重定向“保存一个已有的对象，或者删除一个对象，就清它的详情地址”；“新建的对象不清”。
- **P9**：“只清对象自己的详情地址，不带查询参数”；列表、查找和带查询参数的地址都不清。
- **P10**：“片段、语言、站点这三类不做。”
- **P11**：安装 v3 但未挂载接口、反查不到地址时，“跳过就行，不清，也不能报错”。
- **P12**：页面处理函数放在 v3 接口应用；图片、文档、重定向各放在“自己应用的 v3 接口包里”，由各自应用启动时注册；v3 接口应用“不要反过来导入这几个应用”。
- **P13**：更新设置项参考、v2 到 v3 迁移指南及接口贡献者指南，说明适用版本、清除的地址和跨应用代码的放置与注册。
- **P14**：“现有的测试都要通过”“给新功能补上测试”。
- **P15**：“v2 自己的清缓存行为不要动”；两个版本同时启用时，“两边的地址都会清”。
- **P16**：新测试“不要去 mock HTTP 后端的 purge”，使用 `DummyBackend`；修复它，“把清过的地址记在类上，从 `DummyBackend.urls` 读”，增加类方法 `DummyBackend.reset()` 清空记录。

## B. Where the relevant code is and what its interfaces are

- [wagtail/api/v2/apps.py](<repo>/wagtail/api/v2/apps.py:7)：`WagtailAPIV2AppConfig.ready(self)` 在开关为真时检查应用是否安装，注册处理函数，否则抛 `ImproperlyConfigured`。这是 v3 启动校验的现有范例。
- [wagtail/api/v2/signal_handlers.py](<repo>/wagtail/api/v2/signal_handlers.py:12)：`purge_page_from_cache(instance, **kwargs)`、`purge_image_from_cache(instance, **kwargs)`、`purge_document_from_cache(instance, **kwargs)` 反查详情地址并调用清除函数；`register_signal_handlers()` 对所有页面模型连接 `page_published`、`page_unpublished`，对实际图片和文档模型连接 `post_save`、`post_delete`。后两者用 `kwargs.get("created", False)` 跳过新建；`unregister_signal_handlers()` 供测试清理。
- [wagtail/signal_handlers.py](<repo>/wagtail/signal_handlers.py:33)：`pre_delete_page_unpublish(sender, instance, **kwargs)` 接在 `Page` 的 `pre_delete` 上；删除已发布页面会触发取消发布流程。页面子树和批量删除的现有信号测试见 [test_delete_page.py](<repo>/wagtail/admin/tests/pages/test_delete_page.py:173) 和 [test_bulk_delete.py](<repo>/wagtail/admin/tests/pages/test_bulk_actions/test_bulk_delete.py:163)。
- [wagtail/api/utils.py](<repo>/wagtail/api/utils.py:9)：`get_base_url(request=None)` 返回设置值的 scheme 和 netloc，舍弃路径及末尾斜杠；无设置且无 request 时返回 `None`。v2 随后直接与反查路径相加，缺少设置会报 `TypeError`。
- [wagtail/contrib/frontend_cache/utils.py](<repo>/wagtail/contrib/frontend_cache/utils.py:57)：`purge_url_from_cache(url, backend_settings=None, backends=None)` 委托批量函数入队；`get_backends(backend_settings=None, backends=None)` 每次以 `backend_cls(backend_config)` 构造后端。[tasks.py](<repo>/wagtail/contrib/frontend_cache/tasks.py:17) 的任务按 `HOSTNAMES` 筛选后端，并可能按语言设置展开地址。
- [wagtail/contrib/frontend_cache/backends/dummy.py](<repo>/wagtail/contrib/frontend_cache/backends/dummy.py:4)：现有 `DummyBackend.__init__(self)` 把 `urls` 设为实例列表，`purge(self, url) -> None` 追加地址。它还有构造接口问题：加载器传入配置，但其构造函数不接收配置，且调用 `super().__init__()` 时漏了基类必需的 `params`。基类 `purge_batch(self, urls) -> None` 逐一调用 `purge`；DummyBackend 未从 `backends/__init__.py` 导出。
- [wagtail/api/v3/apps.py](<repo>/wagtail/api/v3/apps.py:5)：`WagtailAPIV3AppConfig.ready(self)` 目前只检查富文本设置，是页面处理函数和依赖校验的启动注册点。
- [wagtail/images/apps.py](<repo>/wagtail/images/apps.py:8)、[wagtail/documents/apps.py](<repo>/wagtail/documents/apps.py:8)、[wagtail/contrib/redirects/apps.py](<repo>/wagtail/contrib/redirects/apps.py:5)：各自 `ready(self)` 从自己的 `api/v3` 包导入路由并调用 `api.add_router(prefix, router)`；目前这些导入和注册没有检查 v3 应用是否安装。图片、文档分别通过 `get_image_model()`、`get_document_model()` 获取实际模型；重定向模型为 [Redirect](<repo>/wagtail/contrib/redirects/models.py:13)。
- [wagtail/api/v3/api.py](<repo>/wagtail/api/v3/api.py:27)：共享 `NinjaAPI(..., urls_namespace="wagtailapi_v3", ...)`。详情反查分别为：
  - `reverse("wagtailapi_v3:detail_page", kwargs={"page_id": id})`
  - `reverse("wagtailapi_v3:detail_image", kwargs={"image_id": id})`
  - `reverse("wagtailapi_v3:detail_document", kwargs={"document_id": id})`
  - `reverse("wagtailapi_v3:detail_redirect", kwargs={"redirect_id": id})`

  四个路由均为 `/{对应_id}/`；反查失败抛 Django `NoReverseMatch`。[urls.py](<repo>/wagtail/api/v3/urls.py:1) 要求在访问 `api.urls` 前注册路由。
- 测试范例：[v2 页面缓存测试](<repo>/wagtail/api/v2/tests/test_pages.py:2117)、[图片缓存测试](<repo>/wagtail/api/v2/tests/test_images.py:653) 和 [文档缓存测试](<repo>/wagtail/api/v2/tests/test_documents.py:661) 使用 `override_settings`、显式注册及注销信号，并用 `captureOnCommitCallbacks(execute=True)` 执行提交回调；新测试须改用 DummyBackend。v3 测试共用 [TestV3Base](<repo>/wagtail/api/v3/tests/base.py:11)；测试 URL 在 [wagtail/test/urls.py](<repo>/wagtail/test/urls.py:38) 挂载。
- 文档：[settings.md](<repo>/docs/reference/settings.md:893) 的 `WAGTAILAPI_USE_FRONTENDCACHE` 段目前称仅支持 v2；[migration.md](<repo>/docs/advanced_topics/api/v3/migration.md:30) 的 Frontend cache 表格行和高风险列表均称 v3 不支持；[api_development.md](<repo>/docs/contributing/api_development.md:1) 是补充跨应用组织及注册说明的位置。

## C. What in the code the person should still decide

无。现有信号、路由和后端接口足以落实已给出的规则。

## D. Where the planner's reading departs from the person's words

- **P4，后端接收范围**：用户说“项目在 `WAGTAILFRONTENDCACHE` 里配了哪些缓存后端，就由哪些后端收到这些地址”；规划者写“由 `WAGTAILFRONTENDCACHE` 中配置的**所有**缓存后端接收”。现有前端缓存任务会按各后端的 `HOSTNAMES` 筛选，因此并非所有已配置后端必然收到每个地址。用户同时要求调用现成功能；实现和文档应保留这一现有筛选行为。
- **P12，现状假设**：规划者假设“项目未安装 v3 应用时不产生副作用”，并提到“不会……误注册”。现有图片、文档和重定向应用的 `ready()` 已无条件导入共享 v3 API 并注册路由；这不是当前代码具备的安装检查。新增缓存处理仍需遵守用户要求的应用归属及启动边界。

其余阅读与用户要求一致。以上为只读代码扫描，未运行测试；后端语言展开和异步任务配置在实际项目中的效果未另行验证。