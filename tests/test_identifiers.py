"""Non-identifying synthetic fixtures for opaque metadata and image sources."""
import io,os,sys,unittest
from pathlib import Path
project=Path(__file__).resolve().parents[1]
base=project/'dist/BidPrivacy-1.4.2' if os.getenv("BID_TEST_DIST")=="1" else project
sys.path[:0]=[str(base/'app'),str(base/'vendor')]
from scan_context import Context, reserved
from identifiers import classify
from PIL import Image,PngImagePlugin

class NamedFields(unittest.TestCase):
    def test_key_variants_and_nonidentity_references(self):
        for k in ('w15:userId','{urn:test}HD_ID','/user-id','hDiD','ProviderUserId','user.id','账号ID','设备码'):
            self.assertIsNotNone(classify(k),k)
        for k in ('authorId','providerId','id','DocumentID','InstanceID','docId','rsid','sessionId','invalid-userId-body','HDIDVersion'):
            self.assertIsNone(classify(k),k)

    def test_explicit_pairs(self):
        values=['https://example.test/?userId=000009&hdid=000015','{"USER_ID": "000009", "HD_ID": "000015"}',
                'UserId%3D000009%3Bhdid%3D000015']
        for value in values:
            ctx=Context()
            ctx.text(value,'元数据 / 链接地址')
            self.assertEqual({i['value'] for i in ctx.items},{'000009','000015'},ctx.items)
            self.assertTrue(reserved(value))
            self.assertTrue(all(i['action']=='review' for i in ctx.items))

    def test_png_and_nested_xmp(self):
        info=PngImagePlugin.PngInfo()
        info.add_text("userId","000150")
        info.add_itxt("XML:com.adobe.xmp",'<meta xmlns:a="urn:test" a:HDID="000053"><a:providerUserId>000218</a:providerUserId></meta>')
        image=io.BytesIO()
        Image.new('RGB',(42,40),'white').save(image,'PNG',pnginfo=info)
        ctx=Context()
        ctx.attachment('内嵌.png',image.getvalue(),'附件')
        hits=[i for i in ctx.items if '标识 ·' in i['kind']]
        self.assertEqual({i['value'] for i in hits},{'000150','000053','000218'},ctx.items)
        self.assertTrue(all('内嵌.png' in i['where'] and i['action']=='review' for i in hits))
        self.assertFalse(ctx.unknown)

    def test_more_named_values_and_preserved_mail_link(self):
        ctx=Context()
        ctx.text('https://example.test/?tenant_id=A123&pcName=office7&hostId=75&设备序列号=00031','元数据')
        ctx.text('mailto:support%40example.test?subject=example','外部链接')
        self.assertEqual({r['value'] for r in ctx.items},
                         {'A123','office7','75','00031','mailto:support@example.test'})
        self.assertTrue(all(i['action']=='review' for i in ctx.items))

if __name__=='__main__':unittest.main()
