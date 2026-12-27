---
name: rnl-syntax
description: RNL 0.4 syntax for semantic annotations, symbols, placement and wiring in SPICE or Spectre. Consult when authoring or debugging unfamiliar records. Reuse in-context guidance for routine edits.
---

# RNL 0.4 语法参考

受管 PDK / 标准单元先按 chipdock-rnl-design 的流程，用 find_symbol、inspect_symbol 核实指定 OA 库的身份、端序与几何，直接编辑 library.json 中的 model_bindings 显式登记。首次布局前逐个 .scs 入口 sync_pdk_symbols，检查回执并回读源文件，按 bounding_box、引脚 xy 和朝向走线。不要推测映射或覆盖现有布局。

受管库每个电路源文件单独定义一个 Cell。父层用相对 include 引入直接依赖，实例保留原端序。符号、样式与 Verilog-A 按实际路径引用。共享定义只改一次。PDK 和标准单元绑定由实际电气行、模型清单及主机核验决定。

本页覆盖常用写法。已有此版本上下文时直接复用。电路的连接、模型、参数和分析由宿主网表定义。RNL 只能描述意图与图形。保留原方言、端序、层级和已有人工布局。

## 迭代稿

新设计先写可仿真的网表，不必先放置或走线。按需要在器件旁写功能、配对、匹配等信息。没有需要标记的地方可以留空。两种方言都为首行保留标题或普通注释，从第二行开始写 RNL。每个使用标准定义的源文件都要在头部显式导入匹配版本的标准包。SPICE 注释每行用 `*`，Spectre 每行用 `//`。版本头放在首个 RNL 记录处。记录在所在文件或子电路的作用域内引用名字，写在对应的 `ends`、`.ends` 或 `.end` 之前。语句用分号分隔，换行不能代替分号。

```spectre
// Divider
// @RNL(type="header") { @VERSION("0.4"); @USE-PACKAGE(name="rnl-std-all", version="0.4") }
simulator lang=spectre
V1 (in 0) vsource dc=1
R1 (in out) resistor r=1k
R2 (out 0) resistor r=1k
// @RNL {
//   #R1 @TEXT("upper", key="role", dy=3);
//   #R2 @TEXT("lower", key="role", dy=-3)
// }
```

`#R1` 是实例，`&out` 是网络，`#R1:2` 是网表端序中从 1 起算的第二端。复杂名称可写 `#"R1":2`、`&"out"`。`%` 命名局部对象，`$` 引用定义。`@TEXT` 给对象加说明，`key` 区分标签，同键可覆盖。避免用自造指令。普通解释也可独立写宿主注释。

以下 SPICE 迭代稿把输入对和镜像关系交给工具理解，不含绝对坐标。示例模型仅为展示端序，不能替代工艺模型。

```spice
* Input stage
* @RNL(type="header") { @VERSION("0.4"); @USE-PACKAGE(name="rnl-std-all", version="0.4") }
.model nch nmos
.model pch pmos
.subckt stage ip im out vb vdd vss
M1 x ip tail vss nch
M2 out im tail vss nch
M3 x x vdd vdd pch
M4 out x vdd vdd pch
M5 tail vb vss vss nch
* @RNL {
*   %pair = #M1(left) #M2(right) #M5(tail) @AS $DIFFERENTIAL_PAIR_N;
*   %mirror = {#M3}(ref) {#M4}(out) @AS $CURRENT_MIRROR_P;
*   {#M1 #M2} @AS $MATCHED
* }
.ends stage
.end
```

按器件极性选用 `$DIFFERENTIAL_PAIR_N` 或 `$DIFFERENTIAL_PAIR_P`，提供左右两支和尾支。电流镜使用 `$CURRENT_MIRROR_N` 或 `$CURRENT_MIRROR_P`，参考支与输出支各为一组。角色括号紧贴对象。同一用法的对象按角色顺序给出或全部写明角色。集合用花括号。只标记真实存在的意图。`@AS` 可能影响求解器的相对约束，仍可省略坐标。

## 交付稿

在分压器示例后追加以下记录。保留上面的电气行和语义标记。坐标采用向右、向上为正的网格。默认电阻与电压源端点相对中心为 (0,2) 和 (0,-2)。为便于编辑，优先使用整数坐标。

```spectre
// @RNL {
//   #V1 @PLACE(-12,0);
//   #R1 @PLACE(0,5) => @ORIENT("R0");
//   #R2 @PLACE(0,-5);
//   &in @WIRE {#V1:1 (-12,7) #R1:1};
//   &out @WIRE {#R1:2 #R2:1};
//   &0 @WIRE {#V1:2 (-12,-7) #R2:2}
// }
```

- `=>` 把上段结果交给下一段。旋转可用 R0、R90、R180、R270，镜像可用 MX、MY、MXR90、MYR90。器件实例的端序不随旋转、镜像改变。
- 线段按所列点依次连接。以同一电气网的端子作首尾，拐点显式给出，保证正交。坐标重合不会建立电气连接。T 接复用同一命名点，例如 `%j = (0,0)`，主线和支线均写 `%j`，需要结点圆点可用 `$JUNCTION @ATTACH %j`。地符号可用 `$GROUND @ATTACH &0 => @PLACE(0,-10)`，核对引脚连线。
- 内置标准库按方言选择符号。MOS 常用端序 D/G/S/B，须按实际主器件核对。无法推断极性时明确绑定 `#M1 @SET-SYMBOL $NMOS_4TERM`，不要为消除绘图警告修改电气模型。
- 自定义符号在局部坐标系内用 `@DEFINE-SYMBOL`，每个可连端口都要有 `@PIN`。下面是双端器件的示意定义，单独替换默认符号时要按新引脚重算线端。多端子电路或 Verilog-A 模块应按声明顺序扩展引脚。

```spectre
// @RNL {
//   %block = @DEFINE-SYMBOL(box=[-2,-2,2,2]) {
//     %top = (0,2) @PIN(terminal=1); %bottom = (0,-2) @PIN(terminal=2);
//     @RECTANGLE {(-2,-1) (2,1)};
//     @LINE {(0,2) (0,1)}; @LINE {(0,-1) (0,-2)};
//     ? @TEXT("${name}", key="name") => @PLACE(3,0)
//   };
//   #R1 @SET-SYMBOL %block
// }
```

## 引脚与走线

- 区分电气端子和图形引脚。`#R1:2` 指电气端子，`#R1::bottom` 指上述符号中的命名引脚。虚拟符号用角色名绑定端子。上例 `stage` 的接口声明包含 `out`，可在其子电路内写 `%port = $IO_PORT @ATTACH &out => @PLACE(8,0)`，布线引用 `%port::pin`。分压器示例中的 `out` 只是内部网络，不能这样挂接端口。
- 显式折线使用 `@WIRE`。对网络设置或取消布线请求使用 `@ROUTE-NET`、`@UNROUTE-NET`。选择器需要递归时显式指定 `recursive=true`。
- 编辑旧稿先核对文件头和标准包版本。画布兼容投影只在内存中生效，迁移时同步核对符号引脚、角色和标准定义，保留原始电气连接。

## 交付检查

先核对当前文件版本，保留人工记录，避免重复追加已存在的布局。修改纯图形时比较电气行，确认节点、参数、模型和分析未变。检查实际交付文件包含可重新打开的布局和走线。求解器预览、语义标记、单纯编译成功均不足以证明可读。按层检查实例是否放齐、端子是否对应、走线是否完整、文字是否遮挡。未连接画布时明确说明未验证。
