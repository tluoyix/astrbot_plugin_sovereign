# 统御核心 v1.21.2

本次更新修复了角色世界的日志接入和不同版本 AstrBot 的工具调用兼容问题。视频处理中的文件检查与清理已移出异步主线程。

### 安装与升级

下载附件 `astrbot_plugin_sovereign-v1.21.2.zip`，在 AstrBot 插件管理页安装。支持 AstrBot 4.29.4 及以上的 4.x 版本。已有用户可沿用原配置和角色数据。

[项目手册](https://github.com/tluoyix/astrbot_plugin_sovereign/blob/v1.21.2/README.md) · [更新记录](https://github.com/tluoyix/astrbot_plugin_sovereign/blob/v1.21.2/CHANGELOG.md)

### 作者与致谢

**第一作者**　tluoyix

**第二作者**　ysyhlly（「群间」作者）

感谢「鱼的心」作者 **Vivy33** 对统御核心的支持。

## 命令

成员使用 /核心菜单 或 /核心帮助 查看本群功能，使用 /停止回复 取消本人的待处理回复。
管理员使用 /核心菜单 自检、/核心管理 status、/核心管理 why 和 /角色世界。
已有的 /统御状态、/统御模式、/世界手账、学习和见闻命令仍可使用。

插件目录仍为 astrbot_plugin_sovereign。配置键、默认值、权限、伙伴插件标识和既有业务数据位置不变。更新前保存程序、配置和有效数据的一致性备份。回滚程序时保留最新的撤权记录和送达游标，不重放未确认任务。
