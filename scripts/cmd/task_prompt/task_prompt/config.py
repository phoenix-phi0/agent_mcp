from __future__ import annotations

DEFAULT_MAX_ASSERTS = 3
DEFAULT_MAX_CHARS = 6000
MAX_LAST_LINE_CHARS = 20000
CONTRACT_FILENAME = 'CONTRACT.json'
CATEGORY_ORDER = ('算法细节/行为', '输入输出', '例子', '后置条件')
HINT_CATEGORIES = ('约定与代码不一致', '未说明提示')
DATA_BEGIN = '<<<资料'
DATA_END = '资料>>>'
NEED_BEGIN = '<<<改动需求'
NEED_END = '改动需求>>>'
LESSONS_HEADING = '## 通用经验'
VAGUE_WORDS = ('应该', '尽量')
OTHERWISE_WORD = '否则'
IDENTIFIER_ALIASES = {}   # 规范名 -> 别名元组，默认空
QUOTE_FENCE_INFO = 'quote'
SUPERSEDE_PHRASES = ('取代裁决', '推翻裁决', '覆盖裁决')
FORBID_MARKERS = ('禁用', '禁止使用', '不得使用', '不要使用', '不再使用', '不使用', '废弃', '弃用', '不允许使用')
FORBID_WINDOW = 20
EXAMPLE_CLAUSE_MARKERS = ('例如', '比如', '示例', 'e.g.')
RETURN_MARKERS = ('返回', '输出', 'Returns', 'return', 'yield')
SIGNATURE_MARKERS = ('签名', '改为', '改成', '变为', '改写为', '增加', '新增', '删除', '移除', '参数', 'signature')
# 签名声明第 ③ 步（括号之后出现的标记词）额外认的写法：「login(a, b) 去掉超时」这类删减描述。
SIGNATURE_AFTER_MARKERS = ('去掉', '去除', '取消')
CALL_EXAMPLE_MARKERS =('例如', '比如', '调用', '用法', 'e.g.')
MAX_SIGNATURE_LINES = 8
NA_CLAUSE_PREFIXES = ('该函数', '本函数', '此函数', '函数')
NA_INPUT_PHRASES = ('无输入', '无参数', '不接收参数')
NA_OUTPUT_PHRASES = ('无返回值', '不返回', 'Returns: None')
NA_EXCEPTION_PHRASES = ('不抛异常', '不会抛出异常', '无异常', '不抛出')
NA_EXAMPLE_PHRASES = ('无例子', '无需例子')
EXAMPLE_MARKERS = ('例如', '示例', 'Example')
CALLABLE_CONTRACT_KINDS = ('函数', '类', 'function', 'class')
SUPPORTED_MODES = ('first', 'rework')
CONDITION_PATTERNS = (r'如果', r'假如', r'若(?!干)', r'只要', r'除非', r'要是', r'一旦', r'仅当', r'只有', r'当[^。！？!?；;\n]{1,30}?时', r'(?<![A-Za-z0-9_])(?:if|when|unless)(?![A-Za-z0-9_])')   # 使用方用 re.IGNORECASE，常量里不存 flags，不含「必须」「需要」
SUPERSEDE_NEGATION_PATTERN = r'(?:不|别|勿|无需|无须|禁止|没有|并非|[Nn]ot\s).{0,4}$'
RULING_REF_PATTERN = r'裁决\s*[\[#]?\s*(\d+)'
ERROR_CODE_PATTERN = r'[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+'
SENTENCE_SPLIT_PATTERN = r'[。！？!?；;\n]'
CLAUSE_SPLIT_PATTERN = r'[。！？!?；;\n,，、]'
TOKEN_PATTERN = r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*'
PATH_REF_PATTERN = r'([\w./-]+\.py)::([A-Za-z_][\w.]*)'
RETURN_RULE_PATTERN = r'(?:返回字段|返回|Returns?)\s*[:：]\s*([^。！？!?；;\n]+)'
RETURN_ADD_PATTERN = r'(?:增加|新增|添加|加上|adds?)\s*(?:字段)?\s*[`"“]?([A-Za-z_]\w*)'
RETURN_DELETE_PATTERN = r'(?:删除|移除|去掉|去除|不再返回|取消|removes?|drops?)\s*(?:返回)?(?:字段)?\s*[`"“]?([A-Za-z_]\w*)'
RETURN_REPLACE_PATTERN = r'(?:返回字段|返回|Returns?)\s*(?:改为|改成|替换为)\s*[:：]?\s*([^。！？!?；;\n]+)'
PARAM_KEEP_PATTERN = r'(?:必须保留|必须包含|须保留|须包含|保留)\s*[`"“]?([A-Za-z_]\w*)[`"“]?\s*参数'
PARAM_DELETE_PATTERN = r'(?:删除|移除|去掉|去除|取消|removes?|drops?)\s*[`"“]?([A-Za-z_]\w*)[`"“]?\s*参数'
# 更宽的删除参数写法：可带「<符号> 的」前缀；组 1 是句中写出的符号（可含「路径::限定名」，可为 None），组 2 是参数名。
PARAM_DELETE_BOUND_PATTERN = (
    r'(?:删除|移除|去掉|去除|取消|removes?|drops?)\s*'
    r'(?:[`"“]?([A-Za-z_][\w./-]*(?:::[A-Za-z_][\w.]*)?)[`"“]?\s*的\s*)?'
    r'[`"“]?([A-Za-z_]\w*)[`"“]?\s*参数'
)
NEGATED_RETURN_PATTERN =r'(?:不|无|没有|未)\s*$'
EXAMPLE_TEXT_PATTERN = r'(?:例如|示例|Examples?)[ \t]*(?:[:：,，][ \t]*)?(?![:：,，])[^\s:：,，]'
EXAMPLE_CONTENT_PATTERN = r'(?:例如|示例|Examples?(?![A-Za-z]))[ \t]*(?:[:：,，][ \t]*)?(?![:：,，])[^\s:：,，]'
