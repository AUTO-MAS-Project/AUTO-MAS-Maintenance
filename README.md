# AUTO-MAS Maintenance

将明日方舟、终末地国服的官方维护公告转换为供 AUTO-MAS 使用的静态 JSON。

- 每小时轮询官网公告，识别停机维护和有明确起止时间的闪断更新。状态变化时上传，版本历史留在数据站。
- [下载最新状态](https://data.auto-mas.top/api/v1/files/auto-mas/Client/maintain-json/download) · [JSON Schema](api/v1/maintain.schema.json)。`maintenance: null` 表示客户端无需按维护状态限制任务。
- [标记提前开服](https://github.com/AUTO-MAS-Project/AUTO-MAS-Maintenance/actions/workflows/mark-opened.yml) 立即将选定游戏的 `maintenance` 设为 `null`。后续[轮询](https://github.com/AUTO-MAS-Project/AUTO-MAS-Maintenance/actions/workflows/update.yml) 按官网公告重新判断。解析失败时，公告正文会出现在运行摘要中。

## Schema

```json
{
  "generated_at": "2026-09-30T17:24:18+08:00",
  "errors": {},
  "detected": {
    "arknights": null,
    "endfield": null
  },
  "overrides": {}
}
```
