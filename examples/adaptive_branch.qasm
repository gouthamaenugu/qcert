OPENQASM 3.0;
include "stdgates.inc";
qubit[3] q;
bit[2] c;
h q[0];
c[0] = measure q[0];
h q[1];
c[1] = measure q[1];
if (c[0] == 1) {
  t q[2];
  t q[2];
} else {
  h q[2];
}
if (c[1] == 1) {
  t q[2];
  t q[2];
}
