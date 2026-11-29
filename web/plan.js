import { decodeFile } from './parts.js';

export async function extractPlan(file) {
  if (!file) throw new Error('분석할 계획서 파일을 선택해 주세요.');
  if (file.size > 10 * 1024 * 1024) throw new Error('10 MB 이하인 계획서만 올릴 수 있어요.');
  if (/\.(txt|md)$/i.test(file.name)) return decodeFile(await file.arrayBuffer());
  if (!/\.pdf$/i.test(file.name)) throw new Error('PDF, TXT, MD 파일만 올릴 수 있어요.');
  const [{ getDocument, GlobalWorkerOptions }, { default: workerUrl }] = await Promise.all([
    import('pdfjs-dist/build/pdf.mjs'), import('pdfjs-dist/build/pdf.worker.min.mjs?url'),
  ]);
  GlobalWorkerOptions.workerSrc = workerUrl;
  const task = getDocument({ data: new Uint8Array(await file.arrayBuffer()), isEvalSupported: false,
    cMapUrl: '/pdf-cmaps/', cMapPacked: true, useSystemFonts: true });
  try {
    const doc = await task.promise;
    if (doc.numPages > 30) throw new Error('PDF는 30쪽까지 분석할 수 있어요.');
    const pages = [];
    for (let i = 1; i <= doc.numPages; i++) {
      const page = await doc.getPage(i);
      const { items } = await page.getTextContent();
      pages.push(items.map((item) => 'str' in item ? `${item.str}${item.hasEOL ? '\n' : ''}` : '').join(''));
    }
    const text = pages.join('\n').trim();
    if (!text) throw new Error('PDF에서 글자를 찾지 못했어요. 스캔본이라면 글자를 복사해 직접 입력해 주세요.');
    return text;
  } catch (error) {
    if (error.name === 'PasswordException') throw new Error('암호가 없는 PDF를 올려 주세요.');
    if (error.name !== 'Error') throw new Error('PDF를 읽을 수 없어요. 파일을 열 수 있는지 확인해 주세요.');
    throw error;
  } finally { await task.destroy(); }
}
