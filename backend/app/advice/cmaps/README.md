# 中文 PDF 字符映射

`Adobe-GB1-UCS2` 来自 [Adobe Mapping Resources for PDF](https://github.com/adobe-type-tools/mapping-resources-pdf/blob/master/pdf2unicode/Adobe-GB1-UCS2)，版本 9.000，原文件保留 Adobe 版权、BSD 三条款许可及免责声明。随应用一同分发，运行时不下载任何表。

原文件的 SHA-256 为 `368b40ec05568faf323cfbbddf23c60d566bbc88e366981eb6541b026381a3b8`。

仅当 PDF 的 Type0 字体使用 Identity-H 或 Identity-V、CID 集合明确为 Adobe-GB1 且缺少 ToUnicode 时使用这张表。解析器把它当作映射数据读取。不要执行其中的 PostScript 指令，也不要从 PDF 提供的路径加载文件。应用打包时应保留本目录和表内许可。
