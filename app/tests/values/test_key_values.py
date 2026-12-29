import pytest

from values.key_values import keys_only, parse_env, validate_env


class TestParseEnv:
  @pytest.mark.parametrize("line, value", [
      ('A="abc #def"', "abc #def"),
      ("A='abc #def'", "abc #def"),
      ("A=abc #def", "abc"),
      ("A=abc#def", "abc#def"),
      ('A="x" # note', "x"),
      ("A=don't stop # note", "don't stop"),
      (r'A="a\nb"', "a\nb"),
      (r"A='a\nb'", r"a\nb"),
      (r"A=a\nb", r"a\nb"),
      (r'A="a\"b"', 'a"b'),
      ("A=a=b=c", "a=b=c"),
      ("A=", ""),
      ("A= # nothing", ""),
      ("A = spaced ", "spaced"),
      ("export A=1", "1"),
      ('A="first\nsecond=="', "first\nsecond=="),
  ])
  def test_a_value_is_read_as_dotenv_reads_it(self, line, value):
    assert parse_env(line) == ((("A", value),), ())

  @pytest.mark.parametrize("value", ["${global.KEY}", '"${global.KEY}"', "'${global.KEY}'", '"${HOME} $X"', "$X ${Y:-z}"])
  def test_a_dollar_is_left_as_it_is_in_and_out_of_quotes(self, value):
    assert parse_env(f"A={value}") == ((("A", value.strip("\"'")),), ())

  def test_comments_and_blank_lines_are_skipped_and_what_cant_be_read_is_named_by_its_line(self):
    assert parse_env("# c\n\nA=1\r\n\n  \nnot a pair\nB=2\nC\n# d\n") == ((("A", "1"), ("B", "2")), (6, 8))


class TestValidateEnv:
  @pytest.mark.parametrize("text", [
      None, "", "\n", "# only a comment", "A=1\nB_2=two words", "\n\nA=1\n\n", 'A=a"b', "A=🚀", "A=1\r\nB=2\r\n", "A=1\n# not a pair",
  ])
  def test_accepts_what_can_be_read(self, text):
    validate_env(text)

  @pytest.mark.parametrize("text, line", [
      ("A=1\nnot a pair", 2),
      ("A", 1),
      ("1KEY=a", 1),
      ("\n\nKEY-NAME=a", 3),
      ("'A B'=a", 1),
      ('A="abc', 1),
      ("A=1\nB='abc\\'", 2),
      ('A="abc"def', 1),
      ("A='one\ntwo'\nB=\"", 3),
      ("A=a\x00b", 1),
  ])
  def test_refuses_what_cant_be_read_naming_the_field_and_the_line(self, text, line):
    with pytest.raises(ValueError, match=f"^Environment variables must contain .* invalid line {line}: "):
      validate_env(text, "Environment variables")

  def test_refuses_what_is_not_text(self):
    with pytest.raises(ValueError, match="must be text"):
      validate_env(5)


class TestKeysOnly:
  @pytest.mark.parametrize("text, kept", [
      ("A=1\nB=secret", "A=\nB="),
      ('PASSWORD="a # b" # note', "PASSWORD="),
      ("PASSWORD=abc #def", "PASSWORD="),
      ("URL=postgres://u:p@db/x?a=b", "URL="),
      ("EMPTY=", "EMPTY="),
      ("# the database\nDB=x\n\n  # indented\nKEY=y", "# the database\nDB=\n\n  # indented\nKEY="),
      ("A=1\r\nB=2\r\n", "A=\nB="),
      ("A=1\nnot a pair\nKEY-NAME=y\nB=2", "A=\nB="),
      ('KEY="-----BEGIN\n# secret\nsecret==\n-----END"\nB=2', "KEY=\nB="),
      ("A=x\x0c#secret", "A="),
      ("", ""),
      (None, None),
  ])
  def test_leaves_out_every_value_and_keeps_the_comment_lines(self, text, kept):
    assert keys_only(text) == kept
