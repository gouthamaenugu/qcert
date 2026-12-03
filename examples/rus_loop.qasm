OPENQASM 3.0;
include "stdgates.inc";
qubit[2] q;
bit[1] flag;
h q[0];
flag[0] = measure q[0];
while (flag[0] != 0) {
  h q[0];
  t q[0];
  cx q[0], q[1];
  t q[1];
  h q[0];
  flag[0] = measure q[0];
}
