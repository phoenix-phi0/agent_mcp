# 交互脚本示例

```python
def run(page, ctx):
    ctx.login('teacher')
    ctx.go('/#/学生管理')
    page.wait_for_selector('table')
    n = page.locator('table tbody tr').count()
    page.click('text=新增')
    page.click('text=保存')                       # 什么都不填直接保存
    page.wait_for_timeout(500)
    ctx.check(page.locator('.error, .toast').count() > 0, '必填项没填时点保存，要提示哪里没填')
    ctx.shot('空表单保存')
```

- 等待用 wait_for_selector / wait_for_function，少用固定的 wait_for_timeout（只在等动画、提示消失时用，500ms 以内）。
- 一个脚本只管一个页面的一组操作，名字用英文和下划线。
- 改数据的操作放在后面，免得影响别的检查；需要的数据用摸底里 prepare 建的假数据。
