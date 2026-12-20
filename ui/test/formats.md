# U8 格式样例

高斯定律的微分形式是 $\nabla \cdot \mathbf{E} = \frac{\rho}{\varepsilon_0}$，积分形式：

$$
\oint_{\partial V} \mathbf{E} \cdot d\mathbf{A} = \frac{Q}{\varepsilon_0}
$$

也可以写成 \(\Phi_E = Q/\varepsilon_0\)，或者单独一行：

\[
\mathbf{A} = \begin{pmatrix} a_{11} & a_{12} \\ a_{21} & a_{22} \end{pmatrix},\quad
f(x) = \begin{cases} x^2 & x \ge 0 \\ -x & \text{否则} \end{cases}
\]

```math
\sum_{n=1}^{\infty} \frac{1}{n^2} = \frac{\pi^2}{6}
```

很宽的公式会自己左右滚动：

$$
a_1 + a_2 + a_3 + a_4 + a_5 + a_6 + a_7 + a_8 + a_9 + a_{10} + a_{11} + a_{12} + a_{13} + a_{14} + a_{15} + a_{16} + a_{17} + a_{18} + a_{19} + a_{20} + a_{21} + a_{22} + a_{23} + a_{24} + a_{25} + a_{26}
$$

不是公式：价格 $5 到 $10，`$HOME/$USER`，$HOME/$USER，foo_bar_baz，花了 $5。

***粗斜体***、_斜体_、__粗体__、\*不是斜体\*、`x*y*z` 和 $x*y*z$。

| 左 | 中 | 右 |
|:--|:-:|--:|
| `a|b` | 3 \| 4 | 第一行<br>第二行 |
| 1 | 2 | 3 |

见脚注[^1]。

[^1]: 脚注的内容，**可以有格式**。

> [!NOTE]
> 提示框：注意这里。

> [!WARNING]
> 小心：会删除文件。

- [x] 勾选框
- [ ] 没勾的

<kbd>Ctrl</kbd> 和 <details>x</details> 仍按文字显示。
