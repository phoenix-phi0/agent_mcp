## 找入口的地方
- PHP：文档根下每个 .php（include 进来的不算入口，但要看它被谁包含）、.htaccess 的 RewriteRule、框架的路由文件。
- WordPress / EC-CUBE 这类 CMS：主题和插件里自己加的页面、短代码、admin-ajax 动作、REST 路由；核心自带的只列站点真正在用的。
- 表单：每个 `<form action>`，包括确认页里隐藏字段的那一个；JS 里 `$.post`、`fetch`、`XMLHttpRequest` 的地址。
- 后台：/admin、/manage、/wp-admin 之类目录，以及靠参数切换的管理功能（如 `?mode=edit`）。
- 下载和上传：生成 CSV/PDF 的脚本、接收文件的脚本、上传后文件存在哪。

## 风险怎么定
- 高：登录和会话、支付和订单、个人信息的录入和显示、后台、会写库或发邮件的表单、上传。
- 中：带参数的列表和详情、搜索、下载。
- 低：静态内容页。

## 流程（flows）的写法
- 好：「问合せ：contact（填姓名、邮箱、内容）→ contact_confirm（显示填的内容，点送信）→ contact_done（显示受付完了，库表 inquiry 多一行，发一封邮件）」。
- 不行：「问合せ流程」。
